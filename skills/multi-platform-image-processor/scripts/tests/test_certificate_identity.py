from pathlib import Path

import pytest

from common.certificate_source import verify_review
from common.product_matcher import infer_product_code, resolve_input_code


@pytest.mark.parametrize("folder,expected", [
    ("KQ99028-样品马甲", "KQ99028"),
    ("kkq26007_童鞋", "KKQ26007"),
    ("KK9908 童装", "KK9908"),
    ("KQ99045样品防晒T", "KQ99045"),
    ("KQ99028-KQ99029", ""),
    ("AX-123_B-测试", "AX-123_B"),
])
def test_folder_code(folder, expected):
    for suffix in ("", "数据包", "03数据包"):
        assert infer_product_code(Path(folder) / suffix) == expected


def test_explicit_code_must_match_folder():
    folder = Path("KQ99028-样品马甲/数据包")
    assert resolve_input_code(folder, " kq99028 ") == "KQ99028"
    assert resolve_input_code(Path("新品/数据包"), "KQ99028") == "KQ99028"
    with pytest.raises(RuntimeError, match="货号"):
        resolve_input_code(folder, "KQ99029")
    with pytest.raises(RuntimeError, match="货号"):
        resolve_input_code(folder, "KQ99028-")


INFO = {"指纹": "image", "款码": "KQ99090"}
REVIEW = {"合格证指纹": "image", "合格证图上货号": "KQ99090"}


@pytest.mark.parametrize("extra", [
    {}, {"合格证图上尺码": "110", "尺码表尺码": [160, 165, 170]},
    {"合格证图上尺码": "110"}, {"尺码表尺码": [150, 160]},
])
def test_same_code_shares_one_certificate(extra):
    verify_review({**REVIEW, **extra}, INFO)


@pytest.mark.parametrize("change", [{"合格证图上货号": "KQ99091"}, {"合格证指纹": "old"}])
def test_shared_certificate_still_requires_same_code_and_image(change):
    with pytest.raises(RuntimeError):
        verify_review({**REVIEW, **change}, INFO)


def test_conflicting_folder_needs_detail_and_unique_spu(monkeypatch):
    from common import certificate_source as source
    folder = Path("KQ99030-小凉帽/数据包")
    monkeypatch.setattr(source, "_codes_by_name", lambda name: {"KQ99038"})
    with pytest.raises(RuntimeError):
        source.resolve_package_code(folder)
    assert source.resolve_package_code(folder, "", "KQ99038", "小凉帽") == "KQ99038"
    with pytest.raises(RuntimeError):
        source.resolve_package_code(folder, "KQ99030", "KQ99038", "小凉帽")
    for candidates in (set(), {"KQ99038", "KQ99039"}, {"KQ99030"}):
        monkeypatch.setattr(source, "_codes_by_name", lambda name: candidates)
        with pytest.raises(RuntimeError):
            source.resolve_package_code(folder, "", "KQ99038", "小凉帽")


def test_same_product_can_have_different_folder_suffix(monkeypatch):
    from common import certificate_source as source
    monkeypatch.setattr(source, "_codes_by_name", lambda name: set())
    assert source.resolve_package_code(Path("KQ99090 样品（成人）/数据包")) == "KQ99090"


def test_only_correct_delivery_directory_uses_confirmed_code():
    from workflows.platform_processing import resolve_source_and_output
    path = Path("KQ99030-小凉帽/数据包")
    actual, output, original = resolve_source_and_output(path, Path("out"), "stamp", "KQ99038")
    assert actual == path and original == path.parent.name
    assert output.name == "KQ99038-小凉帽_stamp"


def test_spu_name_match_is_exact_and_uses_returned_column_order(monkeypatch):
    import json
    from common import certificate_source as source
    monkeypatch.setattr(source, "_config", lambda: {"code_field_id": "code"})
    data = {"fields": ["品名", "款码"], "field_id_list": ["name", "code"], "has_more": False,
            "record_id_list": ["rec1", "rec2"], "data": [["小凉帽", " kq99038 "], ["小凉帽升级版", "KQ99039"]]}
    monkeypatch.setattr(source, "_run", lambda *a: json.dumps({"ok": True, "data": data}))
    assert source._codes_by_name("小凉帽") == {"KQ99038"}
    data["has_more"] = True
    with pytest.raises(RuntimeError):
        source._codes_by_name("小凉帽")


def test_spu_without_code_does_not_override_a_directory(monkeypatch):
    import json
    from common import certificate_source as source
    monkeypatch.setattr(source, "_config", lambda: {"code_field_id": "code"})
    data = {"fields": ["款码", "品名"], "field_id_list": ["code", "name"], "has_more": False,
            "record_id_list": ["rec1"], "data": [[None, "小凉帽"]]}
    monkeypatch.setattr(source, "_run", lambda *a: json.dumps({"ok": True, "data": data}))
    assert source._codes_by_name("小凉帽") == set()


def test_detail_name_conflict_requires_unique_spu(monkeypatch):
    from common import certificate_source as source
    for codes in (set(), {"KQ99030"}, {"KQ99030", "KQ99038"}):
        monkeypatch.setattr(source, "_codes_by_name", lambda _: codes)
        with pytest.raises(RuntimeError, match="小凉帽.*运动裤.*KQ99038"):
            source.check_product_name("KQ99038", "小凉帽", "运动裤")
    monkeypatch.setattr(source, "_codes_by_name", lambda _: {"KQ99090"})
    source.check_product_name("KQ99090", "样品亲子防晒衣", "样品防晒衣（成人）")
    source.check_product_name("KQ99090", "", "样品亲子防晒衣")
