import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from common.certificate_source import fetch_certificate, verify_review
from common.utils import new_report
from workflows.certificate_assets import generate_business_images


FILE = {"name": "KQ99002_155.png", "file_token": "privateToken"}
FIELDS = ["fldCode", "fldPhoto"]


def response(rows, **updates):
    data = dict(field_id_list=FIELDS, data=rows, has_more=False,
                record_id_list=[f"rec{i}" for i in range(len(rows))])
    return json.dumps({"ok": True, "data": {**data, **updates}})


def artwork(path):
    im = Image.new("RGB", (500, 500), (112, 112, 112))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle((0, 90, 499, 409), 20, "white", "black")
    draw.rectangle((60, 125, 300, 150), fill="black")
    draw.rectangle((360, 345, 445, 375), fill="black")
    im.save(path, format="PNG")


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setattr("common.certificate_source._config", lambda: {
        "base_token": "test", "table_id": "table", "code_field_id": FIELDS[0],
        "photo_field_id": FIELDS[1],
    })
    replies = [response([["kq99002 ", [FILE]]])]
    def run(cmd, cwd, **kwargs):
        assert cmd[cmd.index("--as")+1] == "user"
        if cmd[2] == "+record-list":
            assert "KQ99002" in (Path(cwd)/cmd[cmd.index("--filter-json")+1][1:]).read_text("utf-8")
            return subprocess.CompletedProcess(cmd, 0, replies[0])
        assert cmd[2] == "+record-download-attachment"
        assert cmd[cmd.index("--record-id")+1] == "rec0"
        path = Path(cwd)/cmd[cmd.index("--output")+1]
        artwork(path)
        return subprocess.CompletedProcess(cmd, 0, "")
    monkeypatch.setattr("common.certificate_source.shutil.which", lambda name: name)
    monkeypatch.setattr("common.certificate_source.subprocess.run", run)
    return replies


def test_preview_preserves_edges_and_checks_identity(cli, tmp_path):
    info = {}
    path = fetch_certificate(" kq99002 ", tmp_path, info)
    assert "privateToken" not in json.dumps(info)
    assert info["附件名"] == FILE["name"]
    with Image.open(path) as im:
        assert im.size == (386, 251)
        assert im.getpixel((0, 0)) == im.getpixel((385, 250)) == (0, 0, 0)
    review = {"合格证指纹": info["指纹"], "合格证图上货号": "KQ99002"}
    verify_review(review, info)
    for bad in [{}, {"合格证指纹": "stale"}, {"合格证图上货号": "KQ990020"}]:
        with pytest.raises(RuntimeError):
            verify_review({**review, **bad} if bad else {}, info)


@pytest.mark.parametrize("rows", [[], [["KQ99002", None]], [["OTHER,KQ99002", []]],
                                  [["KQ990020", [FILE]]]])
def test_absent(cli, tmp_path, rows):
    cli[0] = response(rows)
    info = {}
    assert fetch_certificate("KQ99002", tmp_path, info) is None
    assert info["回退原因"]
    with pytest.raises(RuntimeError):
        verify_review({"合格证指纹": "was-present"}, info)


@pytest.mark.parametrize("reply", [
    response([["KQ99002", [FILE, FILE]]]), response([["KQ99002", []]]*2),
    response([["KQ99002", [{**FILE, "name": "KQ990020_1.png"}]]]),
    response([["KQ99002", [{"name": "invalid.png"}]]]),
    response([["KQ99002", ""]]), response([["KQ99002"]]),
    response([], has_more=True), response([], field_id_list=["other"]),
    response([["KQ99002", None]], record_id_list=[]), '{"ok":false}', "invalid",
])
def test_uncertain_is_never_empty(cli, tmp_path, reply):
    cli[0] = reply
    with pytest.raises(RuntimeError):
        fetch_certificate("KQ99002", tmp_path, {})


@pytest.mark.parametrize("error", ["denied", "bad_image", "timeout", "blank"])
def test_read_error(cli, tmp_path, error):
    import common.certificate_source as source
    real = source.subprocess.run
    def run(cmd, **kwargs):
        if error == "denied":
            return subprocess.CompletedProcess(cmd, 1, "", "privateToken")
        if cmd[2] == "+record-download-attachment":
            if error == "timeout":
                raise subprocess.TimeoutExpired(cmd, 60)
            path = Path(kwargs["cwd"])/cmd[cmd.index("--output")+1]
            if error == "blank":
                Image.new("RGB", (500, 500), "white").save(path, "PNG")
            else:
                path.write_bytes(b"not image")
            return subprocess.CompletedProcess(cmd, 0, "")
        return real(cmd, **kwargs)
    with patch.object(source.subprocess, "run", run), pytest.raises(RuntimeError) as exc:
        fetch_certificate("KQ99002", tmp_path, {})
    assert "privateToken" not in str(exc.value)


@pytest.mark.parametrize("legacy", [True, False])
def test_business_outputs(cli, tmp_path, legacy):
    context = {"尺码表图片": "table.png", "尺码表区域": [0, 0, 500, 200],
               "尺码单位文字": "cm", "合格证面料完整": True}
    if legacy:
        cli[0] = response([["KQ99002", None]])
    else:
        info = {}
        fetch_certificate("KQ99002", tmp_path, info)
        context.update(合格证指纹=info["指纹"], 合格证图上货号="KQ99002")
    artwork(tmp_path/"table.png")
    report = new_report(tmp_path, None, tmp_path)
    root = tmp_path/"nas"
    if legacy:
        (root/"样品").mkdir(parents=True)
        for size in (90, 110):
            (root/"样品"/f"蓝色{size}.btw").touch()
    def export(selected, output):
        assert selected.name == "蓝色110.btw"
        artwork(output)
        return output
    with patch("workflows.certificate_assets.export_bartender_image", side_effect=export) as fake:
        assert generate_business_images(context, "样品", "蓝色", "棉", tmp_path/"out",
                                        tmp_path, root, report, product_code="KQ99002", run_root=tmp_path/"run"), report["失败项"]
        assert fake.call_count == int(legacy)
    assert len(report["业务图片"]) == 3
    assert all(v["自动质检"] == "通过" for v in report["业务图片"].values())
    assert bool(report["BarTender导出"].get("选中文件")) == legacy


def test_field_order_and_second_fetch(cli, tmp_path):
    cli[0] = response([[[FILE], "KQ99002"]], field_id_list=FIELDS[::-1])
    info = {}
    fetch_certificate("KQ99002", tmp_path, info)
    assert Path(info["原图"]).is_file()
    assert info["记录ID"] == "rec0"
    context = {"合格证指纹": info["指纹"], "合格证图上货号": "KQ99002"}
    cli[0] = response([["KQ99002", None]])
    with pytest.raises(RuntimeError, match="重新复核"):
        generate_business_images(context, "样品", "蓝色", "棉", tmp_path/"out",
                                 tmp_path, tmp_path/"absent", new_report(tmp_path, None, tmp_path),
                                 product_code="KQ99002", run_root=tmp_path/"run")


def test_fabric_never_overprints_electronic_text(tmp_path):
    from common.certificate_composer import compose_certificate
    from common.font_assets import load_font_assets
    from common.settings import skill_root
    source = tmp_path/"source.png"
    im = Image.new("RGB", (500, 300), "white")
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, 499, 299), outline="black")
    draw.rectangle((260, 60, 300, 85), fill="black")
    im.save(source)
    with patch("common.certificate_composer._draw_fabric_text") as draw_text:
        compose_certificate(source, tmp_path/"out.jpg", skill_root()/"assets"/"合格证-经销商地址.jpg",
                            "棉100%", (240, 60), load_font_assets(), 16, protect_existing_text=True)
        draw_text.assert_called_once()
        assert draw_text.call_args.args[2][1] > im.height


def test_init_does_not_require_bartender_on_windows():
    import init
    with patch.object(init.sys, "platform", "win32"), patch.object(init, "load_font_assets", return_value={}), \
            patch.object(init, "find_bartender_resources", side_effect=RuntimeError("未安装")):
        assert init.validate_business_environment()["BarTender"] == "未安装"


def test_adult_and_family_share_certificate_but_not_size_chart(cli, tmp_path):
    info = {}
    fetch_certificate("KQ99002", tmp_path, info)
    results = []
    for variant, color in [("成人", "red"), ("亲子", "green")]:
        source = tmp_path / f"KQ99002 测试{variant}" / "数据包"
        source.mkdir(parents=True)
        Image.new("RGB", (500, 200), color).save(source / "table.png")
        context = {"合格证指纹": info["指纹"], "合格证图上货号": "KQ99002", "合格证面料完整": True,
                   "尺码表图片": "table.png", "尺码表区域": [0, 0, 500, 200], "尺码单位文字": "cm"}
        if variant == "成人":
            context.update(合格证图上尺码="110", 尺码表尺码=[160, 165, 170])
        out = tmp_path / variant
        report = new_report(source, None, out)
        assert generate_business_images(context, "亲子", "蓝色", "棉", out, source, tmp_path/"absent",
                                        report, product_code="KQ99002", run_root=tmp_path/f"run-{variant}")
        results.append({k: Path(v["路径"]).read_bytes() for k, v in report["业务图片"].items()})
    assert results[0]["合格证图"] == results[1]["合格证图"]
    assert results[0]["吊牌图"] == results[1]["吊牌图"]
    assert results[0]["尺码图"] != results[1]["尺码图"]


def test_no_certificate_explains_both_sources(cli, tmp_path):
    cli[0] = response([["KQ99002", []]])
    report = new_report(tmp_path, None, tmp_path)
    with patch("workflows.certificate_assets.export_bartender_image") as exporter:
        assert not generate_business_images({}, "渔夫帽", "蓝色", "棉", tmp_path/"out",
            tmp_path, tmp_path, report, product_code="KQ99002", run_root=tmp_path/"run")
        exporter.assert_not_called()
    message = report["失败项"][0]["信息"]
    for term in ["KQ99002", "渔夫帽", "合格证电子版为空", "共享盘", "没有找到", "未交付", "重跑"]:
        assert term in message


def test_select_only_exact_attachment(cli, tmp_path):
    other = {"name": "KQ990020_155.png", "file_token": "other"}
    cli[0] = response([["KQ99002", [other, FILE]]])
    info = {}
    assert fetch_certificate("KQ99002", tmp_path, info)
    assert info["附件名"] == FILE["name"]


@pytest.mark.parametrize("second", ["KQ99002_110.png", "未知.png"])
def test_conflict_lists_candidates_without_secrets(cli, tmp_path, second):
    cli[0] = response([["KQ99002", [FILE, {"name": second, "file_token": "secret"}]]])
    with pytest.raises(RuntimeError) as error:
        fetch_certificate("KQ99002", tmp_path, {})
    msg = str(error.value)
    assert FILE["name"] in msg and second in msg and "未交付" in msg
    assert "privateToken" not in msg and "secret" not in msg


def test_changed_and_misread_have_specific_errors():
    context = {"合格证指纹": "old", "合格证图上货号": "KQ99002"}
    with pytest.raises(RuntimeError, match="已变化"):
        verify_review(context, {"指纹": "new", "款码": "KQ99002"})
    with pytest.raises(RuntimeError, match="KQ99002.*KQ99003"):
        verify_review(context, {"指纹": "old", "款码": "KQ99003"})
