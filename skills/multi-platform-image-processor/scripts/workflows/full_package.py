from __future__ import annotations

import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from common.nas_paths import to_unc_path
from common.product_sources import resolve_product_data
from common.product_matcher import infer_product_code
from common.certificate_source import check_product_name, resolve_package_code
from common.settings import resolve_business_paths
from common.run_logging import (
    close_run_file_logging,
    configure_run_file_logging,
)
from common.run_workspace import (
    TEXT_REMOVAL_CANDIDATES_ENV,
    create_run_workspace,
    prune_internal_runs,
)
from common.utils import add_report_item, new_report
from common.write_report import write_report

from .business_support import load_plan
from .finish_review import prepare_review
from .certificate_assets import generate_business_images
from .material_correction import apply_material_plan
from .platform_processing import (
    default_output_path,
    default_template_path,
    run_platform_processing,
)

logger = logging.getLogger(__name__)


def run_full_workflow(args: Any) -> int:
    """执行面料、六平台和业务图片完整流程。

    参数：
        args：统一入口解析后的命令行参数。
    返回值：
        暂存成功返回 0，须完成逐项核验后才交付，存在失败项返回 1。
    """
    source = Path(args.source).expanduser().resolve()
    directory_code = infer_product_code(source)
    product_code = args.product_code.strip() or directory_code
    product_name = args.product_name.strip()
    output_root = Path(args.output).expanduser().resolve() if args.output else default_output_path()
    workspace = create_run_workspace(product_code)
    prune_internal_runs(protected=workspace.root)
    report_path = workspace.report_path
    template = default_template_path()
    report = new_report(source, template, output_root)
    run_id = workspace.run_id
    display_product = product_name or product_code or source.parent.name or source.name
    log_path = configure_run_file_logging(workspace.log_path, run_id, display_product)
    report["处理配置"]["运行ID"] = run_id
    report["处理配置"]["产品名"] = display_product
    report["追溯文件"]["运行目录"] = str(workspace.root)
    report["追溯文件"]["内部报告"] = str(report_path)
    report["追溯文件"]["运行日志"] = str(log_path)
    previous_candidates_dir = os.environ.get(TEXT_REMOVAL_CANDIDATES_ENV)
    os.environ[TEXT_REMOVAL_CANDIDATES_ENV] = str(workspace.candidates_dir)
    context_value = getattr(args, "context", "")
    try:
        context = load_plan(Path(context_value).expanduser().resolve()) if context_value else {}
        product_code = resolve_package_code(
            source, args.product_code, context.get("详情货号", ""), context.get("详情品名", ""),
        )
        if directory_code and directory_code != product_code:
            add_report_item(report, "警告", "采用详情与飞书核实的货号，保留原目录",
                            目录货号=directory_code, 正式货号=product_code, 详情品名=context["详情品名"])
        business_paths = resolve_business_paths()
        detail_name = context.get("详情品名", "").strip()
        record = resolve_product_data(
            product_code, detail_name or product_name, business_paths.product_info_root,
        )
        report["产品匹配"] = record.to_report()
        confirmed_product_code = str(record.get("产品货号", "")).strip() or product_code
        if confirmed_product_code.upper() != product_code:
            raise RuntimeError(f"产品资料货号 {confirmed_product_code} 与输入货号 {product_code} 不一致，请核对后重跑")
        confirmed_product_name = str(record.get("产品名称", "")).strip() or product_name
        check_product_name(product_code, detail_name, confirmed_product_name)
        expected = record.get("中文面料")
        representative_color = record.get("颜色")
        report["面料检查"]["中文原文"] = expected
        report["产品匹配"]["代表颜色"] = representative_color
        report["路径"]["源UNC路径"] = str(to_unc_path(source))
        plan_value = str(context.get("面料计划", "")).strip()
        plan_path = Path(plan_value).expanduser().resolve() if plan_value else None
        with TemporaryDirectory(prefix="kocotree-material-") as staging_value:
            detail_overrides = apply_material_plan(
                source,
                expected,
                plan_path,
                Path(staging_value),
                report,
            )
            if detail_overrides is None:
                raise RuntimeError("详情页面料检查未完成，平台派生已停止")

            detail_plan_value = str(context.get("详情计划", "")).strip()
            detail_plan = Path(detail_plan_value).expanduser().resolve() if detail_plan_value else None
            platform_code, product_output = run_platform_processing(
                source,
                template,
                workspace.staging_root,
                report,
                product_code=confirmed_product_code,
                product_name=confirmed_product_name,
                detail_plan=detail_plan,
                detail_overrides=detail_overrides,
                color_name_plan=context.get("颜色命名"),
                delivery_timestamp=workspace.timestamp,
                color_text_plan=context.get("蜂享家爱库存颜色改字", []),
            )
        if platform_code != 0:
            logger.warning("平台处理存在失败项 code=%d", platform_code)

        business_ok = generate_business_images(
            context=context,
            product_name=confirmed_product_name,
            representative_color=representative_color,
            fabric_text=expected,
            product_root=product_output,
            content_root=source,
            certificate_root=business_paths.certificate_root,
            product_code=confirmed_product_code,
            run_root=workspace.root,
            report=report,
        )
        if not business_ok and not report["失败项"]:
            raise RuntimeError("业务图片生成未通过")
        if platform_code != 0 and not report["失败项"]:
            raise RuntimeError("六平台处理未通过")
        report["路径"]["最终输出"] = ""
        if not report["失败项"]:
            prepare_review(report, workspace.root, product_output, output_root, confirmed_product_code)
            logger.info("图片已暂存，尚未交付。逐项看图填写 %s 后执行 python -m workflows.finish_review --run-id %s",
                        workspace.root / "review.json", run_id)
    except Exception as exc:
        report["路径"]["最终输出"] = ""
        message = str(exc)
        if "未交付" not in message:
            message = f"{product_code or display_product} 未交付。{message}"
        add_report_item(report, "失败项", message)
    finally:
        try:
            write_report(report, report_path)
            if report["失败项"]:
                logger.error("%s 未交付。失败原因见 %s", product_code or display_product, report_path)
                for item in report["失败项"]:
                    logger.error("%s %s", item["信息"], item.get("原因") or item.get("错误", ""))
        finally:
            if previous_candidates_dir is None:
                os.environ.pop(TEXT_REMOVAL_CANDIDATES_ENV, None)
            else:
                os.environ[TEXT_REMOVAL_CANDIDATES_ENV] = previous_candidates_dir
            close_run_file_logging()
            prune_internal_runs(protected=workspace.root)
    return 0 if not report["失败项"] else 1
