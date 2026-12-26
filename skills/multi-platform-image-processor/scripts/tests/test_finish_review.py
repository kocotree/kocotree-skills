import json
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from common.delivery_quality_audit import EXPECTED_ASSETS
from common.run_workspace import create_run_workspace, prune_internal_runs
from common.utils import add_image_record, build_platform_directory_names, new_report, write_json
from common.write_report import write_report
from workflows.finish_review import finish_review, prepare_review


@pytest.fixture
def run(tmp_path):
    with patch("common.run_workspace.internal_runs_root", return_value=tmp_path / "runs"):
        workspace = create_run_workspace("KQ99090")
        stage = workspace.staging_root / "亲子"
        output = tmp_path / "成品"
        report = new_report(tmp_path, None, output)
        report["处理配置"].update(运行ID=workspace.run_id, 产品名="亲子")
        for name in build_platform_directory_names("KQ99090", "亲子").values():
            folder = stage / name
            folder.mkdir(parents=True)
            Image.new("RGB", (800, 800), "white").save(folder / "图.jpg")
        for rel, size in EXPECTED_ASSETS.values():
            path = stage / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", size, "white").save(path)
            add_image_record(report, None, path, "业务图片", "测试")
        report["Agent复核建议"].append({"任务名称": "核验业务图", "图片路径": [str(path)]})
        report["风险"].append({"信息": "主图放大"})
        report["警告"].append({"信息": "目录货号更正"})
        prepare_review(report, workspace.root, stage, output, "KQ99090")
        write_report(report, workspace.report_path)
        review = workspace.root / "review.json"
        answers = json.loads(review.read_text())
        assert len(answers["逐项核验"]) == 3
        for item in answers["逐项核验"]:
            item.update(结论="通过", 依据="对照亲子原图确认货号一致、文字清晰")
        yield workspace, stage, output, review, answers


@pytest.mark.parametrize("fault", ["missing", "stale", "duplicate", "empty", "placeholder",
                                   "deleted", "replacement", "wrong-run", "wrong-path"])
def test_refuse_incomplete_review(run, fault):
    ws, stage, output, review, answers = run
    rows = answers["逐项核验"]
    if fault == "missing":
        rows.pop()
    if fault == "duplicate":
        rows[1] = rows[0]
    if fault == "stale":
        rows[0]["内容"] = {}
    if fault == "empty":
        rows[1]["结论"] = ""
    if fault == "placeholder":
        rows[1]["依据"] = "待复核"
    if fault == "deleted":
        (stage / "唯品会/合格证.jpg").unlink()
    if fault == "replacement":
        Image.new("RGB", (800, 800), "red").save(stage / "CBME/图.jpg")
    if fault == "wrong-run":
        answers["运行ID"] += "-2"
    if fault == "wrong-path":
        report = json.loads(ws.report_path.read_text())
        report["路径"]["暂存产品"] = str(stage.parent)
        write_json(ws.report_path, report)
    write_json(review, answers)
    if fault in ("deleted", "replacement"):
        assert finish_review(ws.run_id) is None
        assert json.loads(ws.report_path.read_text())["工作流"]["完成状态"] == "失败"
    else:
        with pytest.raises(RuntimeError):
            finish_review(ws.run_id)
    assert stage.exists() and not output.exists()


def test_rejection_is_failure(run):
    ws, stage, output, review, answers = run
    answers["逐项核验"][0].update(结论="不通过", 依据="原图尺码最后一行被截断")
    write_json(review, answers)
    assert not finish_review(ws.run_id)
    report = json.loads(ws.report_path.read_text())
    assert report["工作流"]["完成状态"] == "失败"
    assert "被截断" in str(report["失败项"])
    assert not output.exists()


def test_publish_once_after_complete_review(run):
    ws, stage, output, review, answers = run
    assert not prune_internal_runs(ws.root.parent, max_bytes=0)
    write_json(review, answers)
    delivery = finish_review(ws.run_id)
    assert delivery == output / stage.name
    assert not stage.exists()
    report = json.loads(ws.report_path.read_text())
    assert report["工作流"]["完成状态"] == "完成"
    assert report["路径"]["最终输出"] == str(delivery)
    assert not report["Agent复核建议"] and not report["风险"] and not report["警告"]
    assert len(report["已核验"]) == 3
    assert not list(delivery.rglob("*.json"))
    records = (ws.root / "image-records.jsonl").read_text().splitlines()
    assert len(records) == 3 and all(Path(json.loads(r)["输出文件"]).exists() for r in records)
    with pytest.raises(RuntimeError):
        finish_review(ws.run_id)


def test_same_sku_candidate_can_replace_original(run):
    ws, stage, output, review, answers = run
    report = json.loads(ws.report_path.read_text())
    target = stage / "站外通用版/图.jpg"
    candidate = ws.candidates_dir / "test.jpg"
    Image.new("RGB", (800, 800), "green").save(candidate)
    report["风险"][0].update(输出文件=str(target), 候选=[{"候选图": str(candidate)}])
    prepare_review(report, ws.root, stage, output, "KQ99090")
    write_json(ws.report_path, report)
    answers["逐项核验"][1]["内容"] = report["风险"][0]
    answers["逐项核验"][1]["依据"] = "候选图文字已清除，背景和商品未发生变化"
    write_json(review, answers)
    target.write_bytes(candidate.read_bytes())
    delivery = finish_review(ws.run_id)
    assert (delivery / target.relative_to(stage)).read_bytes() == candidate.read_bytes()


def test_refuse_invalid_business_asset_even_when_signed(run):
    ws, stage, output, review, answers = run
    path = stage / "唯品会/合格证.jpg"
    Image.new("RGB", (750, 1500), "white").save(path)
    report = json.loads(ws.report_path.read_text())
    prepare_review(report, ws.root, stage, output, "KQ99090")
    write_json(ws.report_path, report)
    write_json(review, answers)
    assert not finish_review(ws.run_id)
    assert "合格证图尺寸不合格" in ws.report_path.read_text()
    assert not output.exists()
