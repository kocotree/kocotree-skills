"""Agent 看图后逐项写入依据，再发布同一次运行的成品。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from common import run_workspace
from common.delivery_quality_audit import audit_business_images
from common.quality_audit import run_quality_audit
from common.utils import (
    add_failure, build_platform_directory_names, image_info, list_images, write_json,
)
from common.write_report import image_records_path, write_report

GROUPS = ("Agent复核建议", "风险", "警告")


def _tasks(report: dict) -> list[dict]:
    return [
        {"类别": group, "序号": index, "内容": item}
        for group in GROUPS for index, item in enumerate(report[group], 1)
    ]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inventory(stage: Path) -> dict:
    files = {}
    for path in stage.rglob("*"):
        if path.is_symlink() or path.resolve() != path:
            raise RuntimeError(f"暂存目录含重定向路径，不能交付 {path}")
        if path.is_file():
            files[str(path.relative_to(stage))] = _digest(path)
    return files


def prepare_review(report: dict, root: Path, stage: Path, output: Path, code: str) -> None:
    """生成独立的逐项清单。未通过前最终输出始终为空。"""
    if not report["Agent复核建议"]:
        raise RuntimeError("缺少业务图片核验清单，请检查业务图片生成步骤后重跑")
    for folder in ("京东", "唯品会"):
        paths = [path for directory in stage.glob(f"*{folder}") for path in list_images(directory, recursive=True)
                 if "透明图" in str(path.relative_to(directory).parent)]
        if paths:
            report["Agent复核建议"].append({
                "任务名称": f"{folder}透明图主体和边缘",
                "图片路径": [str(path.relative_to(stage)) for path in paths],
                "原因": "检查透明通道、主体完整性及边缘，不得切掉商品。",
            })
    report["路径"].update(暂存产品=str(stage), 最终输出="")
    report["处理配置"].update(输出根目录=str(output), 确认货号=code)
    report["暂存文件指纹"] = _inventory(stage)
    report["候选文件指纹"] = {
        item["候选图"]: _digest(Path(item["候选图"]))
        for risk in report["风险"] for item in risk.get("候选", []) if "候选图" in item
    }
    write_json(root / "review.json", {
        "运行ID": root.name,
        "逐项核验": [dict(task, 结论="", 依据="") for task in _tasks(report)],
    })


def _check_answers(report: dict, answers: dict) -> list[dict]:
    tasks = _tasks(report)
    rows = answers.get("逐项核验")
    if not tasks or not isinstance(rows, list) or len(rows) != len(tasks):
        raise RuntimeError("核验条目与报告数量不符，请按本次报告补齐全部条目")
    for task, row in zip(tasks, rows):
        label = f"{task['类别']}第{task['序号']}项"
        if not isinstance(row, dict) or any(row.get(k) != v for k, v in task.items()):
            raise RuntimeError(f"{label}与原始清单不符，请核对运行目录和条目")
        reason = row.get("依据")
        if (row.get("结论") not in ("通过", "不通过") or not isinstance(reason, str)
                or len(reason.strip()) < 4 or any(word in reason for word in
                    ("待复核", "待确认", "未处理", "不确定", "待处理", "未核验", "TODO"))):
            raise RuntimeError(f"{label}缺少明确结论或具体依据，请对照原图和输出图补齐")
    return rows


def _check_files(stage: Path, report: dict) -> None:
    """只允许用本次同一 SKU 的已登记候选替换暂存图。"""
    expected = report["暂存文件指纹"]
    actual = _inventory(stage)
    if expected.keys() != actual.keys():
        names = "、".join(sorted(expected.keys() ^ actual.keys()))
        raise RuntimeError(f"暂存文件有增减（{names}），请重新生成完整产品包")
    for name, digest in actual.items():
        if digest == expected[name]:
            continue
        path = stage / name
        candidates = [
            candidate["候选图"] for item in report["风险"] if item.get("输出文件") == str(path)
            for candidate in item.get("候选", []) if "候选图" in candidate
        ]
        chosen = next((p for p in candidates if report["候选文件指纹"].get(p) == digest), None)
        if not chosen:
            raise RuntimeError(f"文件已变化，未匹配到本次同图候选，请重新生成 {name}")
        for record in report["图片记录"]:
            if record.get("输出文件") == str(path):
                record.update(image_info(path))
                record["处理动作"].append(f"看图后选用候选 {chosen}")
        report.setdefault("选用候选", {})[name] = chosen
    config = report["处理配置"]
    names = build_platform_directory_names(config["确认货号"], config["产品名"])
    dirs = {key: stage / name for key, name in names.items()}
    if set(stage.iterdir()) != set(dirs.values()):
        raise RuntimeError("交付目录与核实后的六平台目录不一致，请重新生成")
    for path in dirs.values():
        if not list_images(path, recursive=True):
            raise RuntimeError(f"平台目录缺少图片，请检查原包并重跑 {path.name}")
    audit_business_images(stage, report)
    audit = {"失败项": [], "警告": []}
    run_quality_audit(audit, dirs)
    report["失败项"].extend(audit["失败项"])
    for warning in audit["警告"]:
        add_failure(report, f"六平台自动检查仍未通过，{warning['信息']}", 详情=warning)


def finish_review(run_id: str) -> Path | None:
    root = run_workspace.internal_runs_root() / run_id
    if (not run_id or Path(run_id).name != run_id or run_id in (".", "..")
            or root.resolve() != root or not root.is_dir()):
        raise RuntimeError("运行目录无效，请使用本次生成的运行ID")
    path = root / "report.json"
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    config = report["处理配置"]
    if (config["运行ID"] != run_id or report["工作流"]["完成状态"] != "进行中"
            or report["失败项"] or report["路径"]["最终输出"]):
        raise RuntimeError("本次任务已结束或有失败项，不能重复交付，请查看报告")
    stage = Path(report["路径"]["暂存产品"])
    output = Path(config["输出根目录"])
    if (stage.parent != root / "staging" or stage.resolve() != stage or not stage.is_dir()
            or not output.is_absolute() or output.resolve().is_relative_to(root.parent)):
        raise RuntimeError("暂存产品或交付位置异常，请检查本次运行目录并重新生成")
    answers = json.loads((root / "review.json").read_text(encoding="utf-8-sig"))
    if answers.get("运行ID") != run_id:
        raise RuntimeError("核验清单来自其他任务，请使用当前运行的清单")
    rows = _check_answers(report, answers)
    records = [json.loads(line) for line in image_records_path(path).read_text(encoding="utf-8").splitlines()]
    if len(records) != report["汇总"]["图片数"] or any(r["运行ID"] != run_id for r in records):
        raise RuntimeError("本次逐图记录缺失或混入其他运行记录，请重新生成")
    report["图片记录"] = records
    for row in rows:
        if row["结论"] == "不通过":
            add_failure(report, f"{row['类别']}第{row['序号']}项不通过，{row['依据']}", 详情=row["内容"])
    if not report["失败项"]:
        try:
            _check_files(stage, report)
        except (RuntimeError, OSError) as exc:
            add_failure(report, str(exc))
    report["已核验"] = rows
    for group in GROUPS:
        report[group] = []
    delivery = None
    if not report["失败项"]:
        delivery = run_workspace.publish_delivery(stage, output)
        report["路径"].pop("暂存产品")
        report.pop("暂存文件指纹")
        report.pop("候选文件指纹")
        report = run_workspace.replace_report_path_prefix(report, stage, delivery)
        report["处理配置"]["输出目录"] = report["路径"]["最终输出"] = str(delivery)
    write_report(report, path)
    return delivery


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    try:
        delivery = finish_review(args.run_id)
        if delivery:
            print(f"核验完成，已交付到 {delivery}")
            return 0
        report = run_workspace.internal_runs_root() / args.run_id / "report.json"
        data = json.loads(report.read_text(encoding="utf-8"))
        print(f"{data['处理配置']['确认货号']} {data['处理配置']['产品名']} 未交付。")
        for issue in data["失败项"]:
            detail = issue.get("详情", {})
            print(issue["信息"], issue.get("文件") or detail.get("文件") or detail.get("目录", ""))
        print(f"请按上述原因修正后重跑。详细记录见 {report}")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"运行 {args.run_id} 核验命令失败，{exc}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
