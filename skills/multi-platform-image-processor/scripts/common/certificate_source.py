"""只读查询产品 SPU 档案。预览和正式制作共用取图、裁边与校验逻辑。"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageOps

from .certificate_composer import trim_white
from .product_matcher import contains_exact_code, infer_product_code, normalize_identity, product_directory, resolve_input_code
from .run_workspace import create_run_workspace
from .settings import config_root, load_json_config


# 只校验目标身份。公开安装包不提供内部表的地址或访问凭据。
BASE_DIGEST = "0de8e5cf8ee55f725db39f9088fab699a1c551a9f66e9188cb23f19bca99d70e"


def _is_target(token: str) -> bool:
    return isinstance(token, str) and hashlib.sha256(token.encode()).hexdigest() == BASE_DIGEST


def _validate_config(config: dict) -> dict:
    if not isinstance(config, dict) or not _is_target(config.get("base_token")):
        raise RuntimeError("合格证来源与指定原表不一致，请用原表链接重新配置")
    for key in ("base_token", "table_id", "code_field_id", "photo_field_id"):
        if not isinstance(config.get(key), str) or not re.fullmatch(r"[A-Za-z0-9]+", config[key]):
            raise RuntimeError(f"合格证表配置不完整：{key}")
    if config["code_field_id"] == config["photo_field_id"]:
        raise RuntimeError("款码和合格证电子版字段配置冲突")
    return config


def _config() -> dict:
    path = config_root() / "certificate_source.local.json"
    if not path.is_file():
        return configure_source()
    return _validate_config(load_json_config(path))


def _run(config: dict, directory: Path, operation: str, *args: str) -> str:
    executable = shutil.which("lark-cli")
    if not executable:
        raise RuntimeError("缺少 lark-cli，请安装并完成飞书用户授权")
    command = [executable, "base", operation, "--as", "user"]
    if "base_token" in config:
        command.extend(["--base-token", config["base_token"]])
    if "table_id" in config:
        command.extend(["--table-id", config["table_id"]])
    command.extend(args)
    step = {"+title-resolve": "搜索合格证原表", "+table-list": "读取数据表列表",
            "+field-list": "读取合格证字段", "+record-download-attachment": "下载合格证附件"
            }.get(operation, "查询产品SPU档案")
    # 下载命令含附件令牌，不能把原始命令、标准输出或异常写入日志。
    try:
        result = subprocess.run(command, cwd=directory, capture_output=True,
                                text=True, encoding="utf-8", timeout=60)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise RuntimeError(f"飞书{step}执行失败或超时，请检查网络后重试") from None
    if result.returncode:
        raise RuntimeError(f"飞书{step}失败，请检查用户授权、表格及附件权限")
    return result.stdout


def _metadata(config: dict, work: Path, operation: str, *args: str) -> dict:
    result = json.loads(_run(config, work, operation, *args))
    if not isinstance(result, dict) or result.get("ok") is not True or not isinstance(result.get("data"), dict):
        raise RuntimeError("飞书未返回有效的表格信息，请检查账号权限")
    return result["data"]


def _find_base(work: Path, url: str) -> str:
    if url:
        parsed = urlsplit(url.strip())
        match = re.fullmatch(r"/base/([A-Za-z0-9]+)/?", parsed.path)
        if (parsed.scheme != "https" or not (parsed.hostname or "").endswith(".feishu.cn")
                or not match or not _is_target(match[1])):
            raise RuntimeError("链接与指定的飞书合格证原表不一致，请使用原表的 /base/ 链接")
        return match[1]
    try:
        data = _metadata({}, work, "+title-resolve", "--title", "商品信息表")
    except RuntimeError as exc:
        raise RuntimeError(f"{exc}。也可用 --setup-url 传入原表链接直接连接") from None
    for item in [data, *data.get("candidates", [])]:
        if isinstance(item, dict) and _is_target(item.get("base_token")):
            return item["base_token"]
    raise RuntimeError("飞书搜索未找到指定合格证原表，请检查权限或用 --setup-url 传入原表链接")


def configure_source(url: str = "") -> dict:
    """通过当前用户可见的元数据定位原表，完整校验后才缓存到本机。"""
    path = config_root() / "certificate_source.local.json"
    with TemporaryDirectory(dir=path.parent) as tmp:
        work = Path(tmp)
        try:
            config = {"base_token": _find_base(work, url)}
            tables = _metadata(config, work, "+table-list")["tables"]
            table, = [row for row in tables if row["name"] == "产品SPU档案"]
            config["table_id"] = table["id"]
            if not re.fullmatch(r"tbl[A-Za-z0-9]+", config["table_id"]):
                raise ValueError
            fields = _metadata(config, work, "+field-list")["fields"]
            for name, key in (("款码", "code_field_id"), ("合格证电子版", "photo_field_id"), ("品名", None)):
                field, = [row for row in fields if row["name"] == name]
                if name == "合格证电子版" and field["type"] != "attachment":
                    raise ValueError
                if key:
                    config[key] = field["id"]
            _validate_config(config)
        except (KeyError, ValueError, TypeError):
            raise RuntimeError("未唯一匹配产品SPU档案、款码、品名或合格证电子版附件列，请检查表结构与权限") from None
        cache = work / path.name
        cache.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        cache.replace(path)
    return config


def _query(config: dict, keyword: str, directory: Path, *, by_name: bool = False) -> list:
    """按品名核实目录，或按款码取附件。两种查询都必须完整返回指定字段。"""
    column = "品名" if by_name else "合格证电子版"
    query = directory / "query.json"
    query.write_text(json.dumps({"logic": "and", "conditions": [
        ["品名" if by_name else "款码", "intersects", keyword]
    ]}, ensure_ascii=False), encoding="utf-8")
    code_id = config["code_field_id"]
    raw = _run(config, directory, "+record-list", "--filter-json", "@query.json",
               "--field-id", "款码", "--field-id", column, "--format", "json")
    matches = []
    try:
        result = json.loads(raw)
        data = result["data"]
        fields, rows, ids = data["field_id_list"], data["data"], data["record_id_list"]
        if by_name:
            names = data["fields"]
            if not isinstance(names, list) or sorted(names) != ["品名", "款码"] or fields[names.index("款码")] != code_id:
                raise ValueError
            value_id = fields[names.index("品名")]
        else:
            value_id = config["photo_field_id"]
        if (result["ok"] is not True or data["has_more"] is not False
                or not isinstance(fields, list) or sorted(fields) != sorted([code_id, value_id]) or code_id == value_id
                or not isinstance(rows, list) or not isinstance(ids, list) or len(rows) != len(ids)):
            raise ValueError
        for row, record_id in zip(rows, ids):
            if not isinstance(row, list) or len(row) != 2 or not isinstance(record_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", record_id):
                raise ValueError
            value = row[fields.index(code_id)]
            if by_name and (value is None or value == ""):
                continue
            if not isinstance(value, str) or not value.strip():
                raise ValueError
            # 查找引用可能在一行中返回多个款码，不能用子串匹配相似款。
            codes = {part.strip().upper() for part in re.split("[,，]", value) if part.strip()}
            cell = row[fields.index(value_id)]
            if by_name:
                if not isinstance(cell, str):
                    raise ValueError
                if cell.strip().casefold() == keyword.casefold():
                    matches.extend(codes)
            elif keyword in codes:
                matches.append((record_id, cell))
    except (TypeError, KeyError, ValueError, IndexError):
        raise RuntimeError("产品SPU档案返回不完整，请核对款码、合格证电子版字段和分页") from None
    return matches


def _codes_by_name(name: str) -> set[str]:
    with TemporaryDirectory() as tmp:
        return set(_query(_config(), name, Path(tmp), by_name=True))


def resolve_package_code(source: Path | None, supplied: str = "",
                         detail_code: str = "", detail_name: str = "") -> str:
    """仅当详情货号和品名由飞书唯一印证时才允许覆盖错误的目录号。"""
    inferred = infer_product_code(source) if source else ""
    detail_code = detail_code.strip().upper()
    detail_name = detail_name.strip()
    if supplied.strip() and detail_code and supplied.strip().upper() != detail_code:
        raise RuntimeError(f"指定货号 {supplied} 与详情货号 {detail_code} 不一致，请核实输入后重跑")
    code = resolve_input_code(None, detail_code or supplied.strip() or inferred)
    if inferred and code != inferred:
        codes = _codes_by_name(detail_name) if detail_name else set()
        if not detail_code or not detail_name or codes != {code}:
            raise RuntimeError(
                f"目录货号 {inferred} 与输入货号 {code} 不同。详情货号 {detail_code or '未提供'}，"
                f"详情品名 {detail_name or '未提供'}，飞书同名款码 {'、'.join(sorted(codes)) or '未能确认'}。"
                "请核对详情图和产品SPU档案，确认唯一对应关系后重跑"
            )
        return code
    # 只有目录名时也检查同名异号；绝不按模糊品名自动换款。
    name = detail_name
    if not name and source and inferred:
        name = re.sub(re.escape(inferred), "", product_directory(source).name,
                      count=1, flags=re.I).strip(" -_—")
    if name:
        codes = _codes_by_name(name)
        if codes and code not in codes:
            raise RuntimeError(f"品名 {name} 在飞书对应 {sorted(codes)}，请核实详情货号及品名")
    return code


def check_product_name(code: str, detail: str, official: str) -> None:
    """目录的成人/亲子后缀无需相同，只检查实际读出的详情品名。"""
    if not detail.strip() or normalize_identity(detail) == normalize_identity(official):
        return
    codes = _codes_by_name(detail.strip())
    if codes != {code}:
        raise RuntimeError(
            f"详情品名“{detail}”与产品资料“{official}”不同，"
            f"飞书同名款码为 {'、'.join(sorted(codes)) or '未找到'}，无法唯一确认是 {code}。"
            "请核对详情产品信息图和产品SPU档案后重跑"
        )


def _subject(source: Path) -> Image.Image:
    """去掉已知灰底标签的连通外框，不按固定像素切价格、洗标或条码。"""
    try:
        with Image.open(source) as opened:
            if getattr(opened, "n_frames", 1) != 1:
                raise RuntimeError("合格证附件包含多帧，请核实")
            rgba = ImageOps.exif_transpose(opened).convert("RGBA")
            im = Image.new("RGB", rgba.size, "white")
            im.paste(rgba, mask=rgba.getchannel("A"))
    except (OSError, ValueError, Image.DecompressionBombError):
        raise RuntimeError("合格证电子版下载结果不是有效图片，请核对附件并重新下载") from None
    gray = (112, 112, 112)
    if im.width == im.height and all(im.getpixel(p) == gray for p in
                                     [(0, 0), (0, -1), (-1, 0), (-1, -1)]):
        mask = im.convert("L").point(lambda v: 0 if v < 250 else 255)
        ImageDraw.floodfill(mask, (0, 0), 128)
        exterior = mask.point(lambda v: 255 if v == 128 else 0)
        im.paste("white", (0, 0, *im.size), exterior)
    subject = trim_white(im)
    if subject.convert("L").getextrema()[0] >= 245 or min(subject.size) < 60:
        raise RuntimeError("合格证电子版空白或内容过小，请核实原图")
    return subject


def _select_file(files: object, code: str) -> dict:
    """只排除文件名明确指向其他款的附件，无法识别的附件不能当作空值。"""
    if not isinstance(files, list) or not all(isinstance(f, dict) for f in files):
        raise RuntimeError("合格证电子版格式异常，请检查附件字段后重跑")
    names = [f.get("name") if isinstance(f.get("name"), str) else "" for f in files]
    possible = []
    for file, name in zip(files, names):
        codes = re.findall(r"(?<![A-Z0-9])(?:KK?Q|KK)[0-9]{4,}(?![A-Z0-9])", name.upper())
        if not codes or code in codes or contains_exact_code(name, code):
            possible.append((file, name, set(codes)))
    if len(possible) == 1:
        file, name, codes = possible[0]
        if contains_exact_code(name, code) and not (codes - {code}):
            return file
    choices = "、".join(name or "无文件名" for name in names)
    raise RuntimeError(
        f"合格证电子版共 {len(files)} 个附件（{choices}），无法唯一确定哪张属于 {code}。"
        "请核对产品SPU档案中的款码和附件名，确认唯一对应的电子版后重跑"
    )


def fetch_certificate(product_code: str, directory: Path, info: dict) -> Path | None:
    """查询失败与查无电子版分开报告，禁止用旧证绕过异常。"""
    try:
        return _fetch_certificate(product_code, directory, info)
    except RuntimeError as exc:
        raise RuntimeError(f"{product_code} 未交付。飞书取证失败，{exc}。未改用共享盘旧证。") from None


def _fetch_certificate(product_code: str, directory: Path, info: dict) -> Path | None:
    """唯一命中才下载；仅查无记录或附件确为空时返回 None。"""
    code = resolve_input_code(None, product_code)
    config = _config()
    info.update(款码=code, 表ID=config["table_id"], 字段="合格证电子版")
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as temp:
        work = Path(temp)
        rows = _query(config, code, work)
        if len(rows) > 1:
            raise RuntimeError(
                f"产品SPU档案存在 {len(rows)} 条同款记录（{'、'.join(row[0] for row in rows)}），"
                "无法唯一确定来源，请核对重复记录后重跑"
            )
        if not rows or rows[0][1] is None or rows[0][1] == []:
            info.update(来源="NAS BarTender", 回退原因="合格证电子版为空" if rows else "无匹配款码")
            if rows:
                info["记录ID"] = rows[0][0]
            return None
        record_id, files = rows[0]
        selected = _select_file(files, code)
        name, token = selected["name"], selected.get("file_token")
        if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", token):
            raise RuntimeError("合格证电子版附件缺少有效下载标识，请检查附件后重跑")
        raw = work / "original.png"
        _run(config, work, "+record-download-attachment", "--record-id", record_id,
             "--file-token", token, "--output", raw.name)
        try:
            subject = _subject(raw)
        except RuntimeError as exc:
            raise RuntimeError(f"附件 {name} 无法使用，{exc}") from None
        digest = hashlib.sha256(raw.read_bytes()).hexdigest()
        original = directory / "certificate-original.png"
        raw.replace(original)
        info["原图"] = str(original)
        path = directory / "certificate.png"
        subject.save(path)
        info.update(来源="产品SPU档案", 记录ID=record_id, 附件名=name, 指纹=digest, 主体图=str(path))
        return path


def verify_review(context: dict, info: dict) -> None:
    """防止预览之后换图、改用另一来源或误套旧图的面料坐标。"""
    if info.get("指纹"):
        if not context.get("合格证指纹"):
            raise RuntimeError("缺少预览记录，请先查看飞书原图，核对图上货号和面料后重跑")
        if context["合格证指纹"] != info["指纹"]:
            raise RuntimeError(f"{info['款码']} 的合格证与预览相比已变化，请重新看图并定位面料后重跑")
        printed = str(context.get("合格证图上货号", "")).strip().upper()
        if printed != info["款码"]:
            raise RuntimeError(f"证上货号 {printed or '未读出'} 与本款 {info['款码']} 不一致，请核对电子版原图后重跑")
    elif context.get("合格证指纹") or context.get("合格证图上货号"):
        raise RuntimeError("电子版已不可用，请重新复核 BarTender 原图后制作")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="供 Agent 在视觉定位前预览合格证")
    parser.add_argument("--source", type=Path, help="产品目录或数据包目录")
    parser.add_argument("--product-code", default="")
    parser.add_argument("--detail-code", default="", help="从本包详情图读到的货号")
    parser.add_argument("--detail-name", default="", help="从本包详情图读到的品名")
    parser.add_argument("--setup-url", help="用指定飞书原表链接配置本机后退出")
    parser.add_argument("--check-source", action="store_true", help="检测本机配置，首次自动查找原表")
    args = parser.parse_args()
    try:
        if args.setup_url or args.check_source:
            if args.setup_url:
                configure_source(args.setup_url)
            else:
                _config()
            print("合格证来源已配置，使用产品SPU档案的合格证电子版")
            raise SystemExit(0)
        code = resolve_package_code(args.source.resolve() if args.source else None,
                                    args.product_code, args.detail_code, args.detail_name)
        metadata = {}
        fetch_certificate(code, create_run_workspace(code).root, metadata)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"合格证预览失败，{exc}\n")
    print(json.dumps(metadata, ensure_ascii=False))
