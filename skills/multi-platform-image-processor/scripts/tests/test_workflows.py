from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

import main as main_module
from common.delivery_quality_audit import audit_business_images
from common.material_editor import verify_non_target_unchanged
from common.product_sources import ProductData
from common.run_workspace import RunWorkspace, prune_internal_runs, publish_delivery
from common.utils import new_report
from common.write_report import write_report
from workflows.full_package import run_full_workflow
from workflows.certificate_assets import _resolve_certificate_fabric_settings
from workflows.material_correction import apply_material_plan
from workflows.platform_processing import resolve_source_and_output, run_platform_processing


class UnifiedEntryTests(unittest.TestCase):
    """验证单一完整流程入口。"""

    def test_public_arguments_are_minimal(self) -> None:
        """验证公开入口只要求源目录，并接受三个可选参数。"""
        args = main_module.parse_args(["--source", "产品"])

        self.assertEqual(args.source, "产品")
        self.assertEqual(args.output, "")
        self.assertEqual(args.product_code, "")
        self.assertEqual(args.product_name, "")

    def test_main_runs_complete_workflow(self) -> None:
        """验证入口始终调用完整处理流程。"""
        with patch("main.configure_runtime_environment"), patch(
            "main.ensure_token",
        ), patch("main.run_full_workflow", return_value=0) as runner:
            code = main_module.main(["--source", "产品"])

        self.assertEqual(code, 0)
        runner.assert_called_once()

    def test_direct_product_directory_keeps_product_name_in_output(self) -> None:
        """验证直接输入素材目录时输出包保留产品目录名。"""
        source = Path("KQ26193 小跃动自在裤")
        resolved_source, output, product_name = resolve_source_and_output(
            source,
            Path("输出"),
        )

        self.assertEqual(resolved_source, source)
        self.assertEqual(product_name, source.name)
        self.assertRegex(output.name, r"^KQ26193 小跃动自在裤_\d{8}-\d{6}$")

    def test_fixed_timestamp_is_used_for_delivery_name(self) -> None:
        """验证内部暂存和最终交付使用同一个固定时间戳。"""
        source = Path("KQ26193 小跃动自在裤")
        _, output, _ = resolve_source_and_output(
            source,
            Path("输出"),
            "20260818-141603",
        )

        self.assertEqual(output.name, "KQ26193 小跃动自在裤_20260818-141603")


class RunWorkspaceTests(unittest.TestCase):
    """验证内部运行区发布和容量清理。"""

    def test_publish_delivery_leaves_only_final_product(self) -> None:
        """验证暂存产品包整体发布后删除暂存目录。"""
        with TemporaryDirectory() as temp_dir_value:
            root = Path(temp_dir_value)
            staging_product = root / "运行" / "staging" / "产品_20260818-141603"
            for platform in (
                "天猫通用版",
                "CBME",
                "蜂享家＋爱库存",
                "产品-京东",
                "唯品会",
                "站外通用版",
            ):
                (staging_product / platform).mkdir(parents=True)
            output_root = root / "用户输出"

            delivery = publish_delivery(staging_product, output_root)

            self.assertEqual(delivery, output_root / "产品_20260818-141603")
            self.assertTrue(delivery.is_dir())
            self.assertFalse((root / "运行" / "staging").exists())
            self.assertEqual([path.name for path in output_root.iterdir()], [delivery.name])

    def test_prune_internal_runs_removes_oldest_whole_run(self) -> None:
        """验证超过容量时删除最旧运行且保护当前运行。"""
        with TemporaryDirectory() as temp_dir_value:
            runs_root = Path(temp_dir_value)
            old = runs_root / "旧运行"
            recent = runs_root / "新运行"
            active = runs_root / "当前运行"
            for index, path in enumerate((old, recent, active), start=1):
                path.mkdir()
                (path / "artifact.bin").write_bytes(b"123456")
                os.utime(path, (index, index))

            removed = prune_internal_runs(runs_root, max_bytes=12, protected=active)

            self.assertEqual(removed, [old])
            self.assertFalse(old.exists())
            self.assertTrue(recent.is_dir())
            self.assertTrue(active.is_dir())


class WorkflowReportTests(unittest.TestCase):
    """验证完整处理报告和业务图片自动质检。"""

    def test_report_status_reflects_review_and_failures(self) -> None:
        """验证完成状态由失败项和复核项决定。"""
        with TemporaryDirectory() as temp_dir_value:
            root = Path(temp_dir_value)
            report = new_report(root, None, root)
            report["Agent复核建议"].append({"任务名称": "视觉复核"})
            path = root / "report.json"
            write_report(report, path)
            data = json.loads(path.read_text(encoding="utf-8"))

            self.assertEqual(data["工作流"]["完成状态"], "进行中")
            self.assertEqual(data["汇总"]["Agent复核建议数"], 1)

    def test_delivery_audit_checks_fixed_sizes(self) -> None:
        """验证三张业务图片的固定路径和尺寸。"""
        with TemporaryDirectory() as temp_dir_value:
            root = Path(temp_dir_value)
            assets = {
                root / "唯品会" / "合格证.jpg": (750, 1600),
                root / "天猫通用版" / "吊牌图.jpg": (800, 800),
                root / "蜂享家＋爱库存" / "尺码图" / "尺码图.jpg": (800, 800),
            }
            for path, size in assets.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", size, "white").save(path, "JPEG")
            report = new_report(root, None, root)

            self.assertTrue(audit_business_images(root, report))
            self.assertFalse(report["失败项"])

    def test_delivery_audit_rejects_business_image_over_500kb(self) -> None:
        """验证业务图片超过 500KB 时记录失败项。"""
        with TemporaryDirectory() as temp_dir_value:
            root = Path(temp_dir_value)
            assets = {
                root / "唯品会" / "合格证.jpg": (750, 1600),
                root / "天猫通用版" / "吊牌图.jpg": (800, 800),
                root / "蜂享家＋爱库存" / "尺码图" / "尺码图.jpg": (800, 800),
            }
            for path, size in assets.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", size, "white").save(path, "JPEG")
            oversized = root / "唯品会" / "合格证.jpg"
            oversized.write_bytes(oversized.read_bytes() + b"0" * (501 * 1024))
            report = new_report(root, None, root)

            self.assertFalse(audit_business_images(root, report))
            self.assertTrue(any("超过500KB" in item["信息"] for item in report["失败项"]))


class CertificateFabricSettingsTests(unittest.TestCase):
    """验证合格证根据原内容完整性决定面料处理方式。"""

    def test_complete_original_certificate_keeps_existing_material(self) -> None:
        """验证原合格证面料完整时不新增 Excel 面料。"""
        text, anchor, font_size = _resolve_certificate_fabric_settings(
            {"合格证面料完整": True},
            "杯身内胆：06Cr17Ni12Mo2(内胆S316)",
        )

        self.assertEqual(text, "")
        self.assertIsNone(anchor)
        self.assertEqual(font_size, 0)

    def test_incomplete_original_certificate_uses_excel_material(self) -> None:
        """验证原合格证面料不完整时使用 Excel 原文和视觉定位。"""
        text, anchor, font_size = _resolve_certificate_fabric_settings(
            {
                "合格证面料完整": False,
                "合格证面料锚点": [320, 180],
                "合格证面料字号": 20,
            },
            "杯身内胆：06Cr17Ni12Mo2(内胆S316)",
        )

        self.assertEqual(text, "杯身内胆：06Cr17Ni12Mo2(内胆S316)")
        self.assertEqual(anchor, (320, 180))
        self.assertEqual(font_size, 20)

    def test_missing_completeness_result_is_rejected(self) -> None:
        """验证缺少原合格证面料结论时不能盲目新增文字。"""
        with self.assertRaisesRegex(ValueError, "完整性结论"):
            _resolve_certificate_fabric_settings({}, "100%聚酯纤维")


class MaterialPlanTests(unittest.TestCase):
    """验证 Agent 视觉计划驱动局部面料修正。"""

    def test_empty_material_regions_records_completed_inspection(self) -> None:
        """验证视觉确认无目标字段时仍能完成面料检查。"""
        with TemporaryDirectory() as temp_dir_value:
            root = Path(temp_dir_value)
            plan = root / "plan.json"
            plan.write_text(json.dumps({"面料区域": []}, ensure_ascii=False), encoding="utf-8")
            report = new_report(root, None, root)

            replacements = apply_material_plan(root, "100%聚酯纤维", plan, root / "临时修正版", report)

            self.assertEqual(replacements, {})
            self.assertFalse(report["失败项"])
            self.assertEqual(
                report["面料检查"]["检查项"][0]["检查结论"],
                "详情页未发现需要重绘的面料字段",
            )

    def test_material_plan_outputs_correction_without_changing_source(self) -> None:
        """验证 JPEG 面料修正版使用无损临时图且原图保持不变。"""
        with TemporaryDirectory() as temp_dir_value:
            root = Path(temp_dir_value)
            detail = root / "数据包" / "详情" / "静态" / "601.jpg"
            detail.parent.mkdir(parents=True)
            source_image = Image.new("RGB", (900, 300), (245, 245, 245))
            draw = ImageDraw.Draw(source_image)
            draw.rectangle((450, 95, 779, 114), fill=(25, 25, 25))
            draw.rectangle((560, 135, 779, 154), fill=(25, 25, 25))
            draw.rectangle((700, 20, 779, 45), fill=(25, 25, 25))
            draw.rectangle((710, 230, 779, 255), fill=(25, 25, 25))
            source_image.save(detail, "JPEG", quality=95)
            plan = root / "plan.json"
            plan.write_text(
                json.dumps(
                    {
                        "面料区域": [
                            {
                                "图片": "数据包/详情/静态/601.jpg",
                                "识别原文": "棉90%氨纶10%",
                                "区域": [100, 80, 800, 180],
                                "右侧字段参考区域": [
                                    [650, 10, 800, 60],
                                    [650, 220, 800, 270]
                                ],
                                "颜色": [20, 20, 20],
                                "背景色": [245, 245, 245],
                                "内边距": [10, 15],
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            report = new_report(root, None, root)
            original_bytes = detail.read_bytes()
            staging = root / "临时修正版"

            with patch(
                "workflows.material_correction.verify_non_target_unchanged",
                wraps=verify_non_target_unchanged,
            ) as verifier:
                replacements = apply_material_plan(
                    root,
                    "棉95%氨纶5%",
                    plan,
                    staging,
                    report,
                )

            self.assertIsNotNone(replacements)
            self.assertEqual(verifier.call_args.kwargs["difference_threshold"], 12)
            self.assertFalse(report["失败项"])
            self.assertTrue(report["面料检查"]["检查项"][0]["已修改"])
            self.assertEqual(report["面料检查"]["检查项"][0]["测量右边界"], 780)
            self.assertGreater(report["面料检查"]["检查项"][0]["测量字号"], 0)
            self.assertEqual(detail.read_bytes(), original_bytes)
            corrected = replacements[detail.resolve()]
            self.assertTrue(corrected.is_file())
            self.assertEqual(corrected.name, "601.jpg.png")
            with Image.open(corrected) as corrected_image:
                self.assertEqual(corrected_image.format, "PNG")
            self.assertNotEqual(corrected.read_bytes(), original_bytes)


class FullWorkflowTests(unittest.TestCase):
    """验证完整流程按面料、平台、业务图片顺序编排。"""

    def test_platform_processing_preserves_confirmed_product_name(self) -> None:
        """验证平台入口使用确认产品名称生成京东目录。"""
        with TemporaryDirectory() as temp_dir_value:
            root = Path(temp_dir_value)
            source = root / "kocotree-pack-random" / "数据包"
            source.mkdir(parents=True)
            output_root = root / "输出"
            with patch(
                "workflows.platform_processing.copy_template_empty_dirs",
            ), patch(
                "workflows.platform_processing.build_tmall",
                return_value=output_root / "天猫通用版",
            ), patch(
                "workflows.platform_processing.derive_cbme",
            ), patch(
                "workflows.platform_processing.derive_jd",
            ) as derive_jd, patch(
                "workflows.platform_processing.derive_vip",
            ), patch(
                "workflows.platform_processing.derive_fengxiang_aikucun",
            ), patch(
                "workflows.platform_processing.derive_offsite",
            ), patch(
                "workflows.platform_processing.run_quality_audit",
            ), patch(
                "workflows.platform_processing.resolve_color_names",
                return_value={},
            ):
                report = new_report(source, root / "模板", output_root)
                code, output = run_platform_processing(
                    source,
                    root / "模板",
                    output_root,
                    report,
                    product_code="KQ26143",
                    product_name="儿童长裤",
                )

            self.assertEqual(code, 0)
            expected_jd = output / "KQ26143 儿童长裤-京东"
            self.assertEqual(derive_jd.call_args.args[2], expected_jd)
            self.assertEqual(report["处理配置"]["产品名"], "儿童长裤")

    def test_full_workflow_orchestrates_all_layers(self) -> None:
        """验证完整流程使用原始输入和临时修正版生成交付包。"""
        with TemporaryDirectory() as temp_dir_value:
            root = Path(temp_dir_value)
            source = root / "产品" / "数据包"
            source.mkdir(parents=True)
            output = root / "输出"
            run_root = root / "内部运行" / "20260818-141603-KQ26143"
            workspace = RunWorkspace(
                run_id="20260818-141603-KQ26143",
                timestamp="20260818-141603",
                root=run_root,
                staging_root=run_root / "staging",
                report_path=run_root / "report.json",
                log_path=run_root / "run.log",
                candidates_dir=run_root / "candidates",
            )
            workspace.staging_root.mkdir(parents=True)
            workspace.candidates_dir.mkdir()
            staging_product = workspace.staging_root / "产品_20260818-141603"
            staging_product.mkdir()
            record = ProductData(
                {
                    "产品货号": "KQ26143",
                    "产品名称": "儿童长裤",
                    "中文面料": "棉95%氨纶5%",
                    "规格": "蓝色110",
                    "颜色": "蓝色",
                },
            )
            args = SimpleNamespace(
                source=str(source),
                output=str(output),
                product_code="KQ26143",
                product_name="儿童长裤",
                material_plan="plan.json",
            )
            with patch(
                "workflows.full_package.create_run_workspace",
                return_value=workspace,
            ), patch("workflows.full_package.prune_internal_runs"), patch(
                "workflows.full_package.resolve_business_paths",
            ) as resolve_paths, patch(
                "workflows.full_package.resolve_product_data",
                return_value=record,
            ), patch(
                "workflows.full_package.apply_material_plan",
                return_value={},
            ) as material, patch(
                "workflows.full_package.run_platform_processing",
                return_value=(0, staging_product),
            ) as platform, patch(
                "workflows.full_package.generate_business_images",
                side_effect=lambda **kw: kw["report"]["Agent复核建议"].append({"任务名称": "业务图"}) or True,
            ) as business:
                resolve_paths.return_value.product_info_root = root
                resolve_paths.return_value.certificate_root = root
                code = run_full_workflow(args)

            self.assertEqual(code, 0)
            material.assert_called_once()
            platform.assert_called_once()
            self.assertEqual(platform.call_args.kwargs["product_code"], "KQ26143")
            self.assertEqual(platform.call_args.kwargs["product_name"], "儿童长裤")
            self.assertEqual(platform.call_args.args[0], source.resolve())
            self.assertEqual(platform.call_args.args[2], workspace.staging_root)
            self.assertEqual(platform.call_args.kwargs["detail_overrides"], {})
            self.assertEqual(platform.call_args.kwargs["delivery_timestamp"], workspace.timestamp)
            business.assert_called_once()
            self.assertEqual(business.call_args.kwargs["product_code"], "KQ26143")
            self.assertEqual(business.call_args.kwargs["product_name"], "儿童长裤")
            self.assertEqual(business.call_args.kwargs["representative_color"], "蓝色")
            self.assertEqual(business.call_args.kwargs["fabric_text"], "棉95%氨纶5%")
            self.assertEqual(business.call_args.kwargs["content_root"], source.resolve())
            self.assertFalse(material.call_args.args[3].exists())
            delivery = output / "产品_20260818-141603"
            self.assertFalse(delivery.exists())
            self.assertTrue(staging_product.is_dir())
            self.assertTrue((workspace.root / "review.json").is_file())
            data = json.loads(workspace.report_path.read_text(encoding="utf-8"))
            self.assertEqual(data["工作流"]["完成状态"], "进行中")
            self.assertEqual(data["路径"]["最终输出"], "")
            self.assertEqual(data["面料检查"]["中文原文"], "棉95%氨纶5%")
            self.assertEqual(business.call_args.kwargs["certificate_root"], root)


if __name__ == "__main__":
    unittest.main()
