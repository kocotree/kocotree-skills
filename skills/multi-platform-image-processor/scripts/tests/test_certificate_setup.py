import hashlib
import json

import pytest

from common import certificate_source as source


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(source, "config_root", lambda: tmp_path)
    monkeypatch.setattr(source, "BASE_DIGEST", hashlib.sha256(b"chosen").hexdigest())
    responses = {
        "+title-resolve": {"candidates": [{"base_token": "copy"}, {"base_token": "chosen"}]},
        "+table-list": {"tables": [{"id": "tblTest", "name": "产品SPU档案"}]},
        "+field-list": {"fields": [{"id": "fld1", "name": "品名", "type": "lookup"},
                                    {"id": "fld2", "name": "合格证电子版", "type": "attachment"},
                                    {"id": "fld3", "name": "款码", "type": "lookup"}]},
    }
    def query(config, directory, operation, *args):
        if operation != "+title-resolve":
            assert config["base_token"] == "chosen"
        return json.dumps({"ok": True, "data": responses[operation]})
    monkeypatch.setattr(source, "_run", query)
    return responses, tmp_path / "certificate_source.local.json"


def test_fresh_install_and_cache(setup):
    replies, path = setup
    config = source._config()
    assert config == dict(base_token="chosen", table_id="tblTest", code_field_id="fld3", photo_field_id="fld2")
    replies.clear()
    assert source._config() == config == json.loads(path.read_text())


@pytest.mark.parametrize("bad", ["wrong", "missing", "duplicate", "type", "invalid"])
def test_wrong_or_incomplete_source_never_cached(setup, bad):
    replies, path = setup
    if bad == "wrong":
        replies["+title-resolve"] = {"base_token": "copy"}
    if bad == "missing":
        replies["+field-list"]["fields"].pop()
    if bad == "duplicate":
        replies["+table-list"]["tables"] *= 2
    if bad == "type":
        replies["+field-list"]["fields"][1]["type"] = "text"
    if bad == "invalid":
        replies["+table-list"]["tables"][0]["id"] = ""
    with pytest.raises(RuntimeError):
        source._config()
    assert not path.exists()


def test_direct_link_without_search_permission(setup):
    replies, path = setup
    replies.pop("+title-resolve")
    with pytest.raises(RuntimeError):
        source.configure_source("https://example.feishu.cn/base/copy")
    assert not path.exists()
    source.configure_source("https://example.feishu.cn/base/chosen?from=from_copylink")
    assert source._config()["table_id"] == "tblTest"
