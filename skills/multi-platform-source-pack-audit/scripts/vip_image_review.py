"""按款汇总主图和详情的目视证据。脚本不从文件名或 OCR 推断画面内容。"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

TYPES = {
    "服饰": ("正面", "背面", "侧面", "细节", "模特上身", "平铺", "内里"),
    "鞋": ("正面", "鞋底", "侧面", "细节", "鞋跟/鞋背", "平铺"),
    "包": ("正面", "背面", "内里", "平铺", "细节", "模特上身"),
}
KEYS = {"服饰": ("正面", "模特上身"), "鞋": ("正面", "鞋底"), "包": ("正面", "内里")}
TYPES.update(
    {
        "袜子": ("侧面", "平铺", "细节"),
        "文胸/内衣": ("正面", "背面", "内里", "平铺", "细节"),
        "内裤": ("正面", "背面", "内里裆部", "平铺", "细节"),
    }
)
KEYS.update(
    {"袜子": TYPES["袜子"], "文胸/内衣": ("正面", "内里"), "内裤": ("正面", "内里裆部")}
)
COATS = ("马甲", "冲锋衣", "棉服", "外套", "夹克", "羽绒服", "大衣")
DETAILS = {"详情", "详情页", "详情图", "详情页切片", "详情切片"}
MAINS = {"主图", "更新主图", "商品主图"}
THRESHOLD = 4


def category_hint(name):
    """名称只用于建议品类，复核人按当前款商品资料修正。"""
    if "鞋" in name or "靴" in name:
        return "鞋"
    if "包" in name and "包屁衣" not in name:
        return "包"
    return "服饰"


def special_kind(name):
    if "内裤" in name:
        return "内裤"
    if "文胸" in name or "内衣" in name:
        return "文胸/内衣"
    return "袜子" if "袜" in name else ""


def is_coat(name):
    return any(word in name for word in COATS)


def candidates(rows):
    result = {}
    for row in rows:
        if row["is_image"].lower() != "true":
            continue
        path = row["relative_path"]
        module = row["module"]
        if module in MAINS | DETAILS or re.fullmatch(
            r"\d{3,4}(?:[xX×-]\d{3,4})?", module
        ):
            if path in result:
                raise ValueError(f"台账路径重复，无法定位证据 {path}")
            result[path] = row
    return result


def template(rows, code, name):
    return {
        "code": code,
        "name": name,
        "category": category_hint(name),
        "colors": [],
        "lining": "yes" if is_coat(name) else "unknown",
        "fleece": "unknown",
        "basis": "",
        "images": {
            path: {
                "sha256": row["sha256"],
                "status": "pending",
                "types": [],
                "surface": "",
                "lining": [],
                "fleece": [],
                "note": "",
            }
            for path, row in candidates(rows).items()
        },
    }


def labels(values, field):
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not value.strip() or value != value.strip()
        for value in values
    ):
        raise ValueError(f"{field} 必须是有效名称列表")
    return set(values)


def sku_colors(records):
    """只拆分与码表尺码一致的明确后缀，如 丁香紫120 对应 120/56。"""
    for record in records:
        spec = str(record.get("颜色规格") or "").strip()
        size = str(record.get("尺寸（例子110/52）") or "").split("/")[0].strip()
        if size.isdigit() and spec.endswith(size):
            color = spec.removesuffix(size).rstrip(" -_")
            if color and color[-1].isalpha():
                yield color


def evaluate(rows, review, code, sku_records=()):
    """复算覆盖、关键图和逐色证据。输入不完整与商品缺图是两类不同的结果。"""
    category = review["category"]
    name = review["name"]
    if not code or review["code"] != code or not name.strip() or category not in TYPES:
        raise ValueError("核对当前货号、品名和品类")
    if not review["basis"].strip():
        raise ValueError("请记录品类、颜色、内里适用性和加绒宣传的判断依据")
    colors = labels(review["colors"], "颜色")
    special = special_kind(name) if category == "服饰" else ""
    group = special or category
    allowed = TYPES[group]
    flags = {"lining": review["lining"], "fleece": review["fleece"]}
    if any(flag not in ("yes", "no", "unknown") for flag in flags.values()):
        raise ValueError("请核对逐色要求")
    if is_coat(name):
        flags["lining"] = "yes"
    if "yes" in flags.values():
        missing_colors = set(sku_colors(sku_records)) - colors
        if missing_colors:
            raise ValueError(
                f"逐色专项漏列码表颜色 {'、'.join(sorted(missing_colors))}"
            )
    checks = {"内里": "lining", "里绒": "fleece"}
    pool = candidates(rows)
    if set(pool) != set(review["images"]):
        raise ValueError("唯品会证据与当前台账范围不符，检查遗漏或多余图片")
    found, uncertain, excluded, seen = {}, {}, {}, {}
    by_color = {title: {} for title in checks}
    modules = set()
    for path, row in pool.items():
        item = review["images"][path]
        status, note = item["status"], item["note"].strip()
        if item["sha256"] != row["sha256"] or not note:
            raise ValueError(f"图片已更换或缺少画面说明 {path}")
        types = labels(item["types"], path)
        if not types.issubset(allowed):
            raise ValueError(f"图片类型与{category}不匹配 {path}")
        if status not in ("checked", "needs_review", "excluded"):
            raise ValueError(f"尚未逐图复核 {path}")
        if status != "checked" and (types or item["lining"] or item["fleece"]):
            raise ValueError(f"未确认的图片不能作证 {path}")
        if status == "excluded":
            excluded[path] = note
            continue
        modules.add("详情" if row["module"] in DETAILS else "主图")
        if status == "needs_review":
            uncertain[path] = note
            continue
        if row["open_status"] != "ok" or not row["sha256"]:
            raise ValueError(f"图片无法读取或未计算哈希，请标为 needs_review {path}")
        surface = item.get("surface", "")
        if (
            item["lining"] or (category != "包" and types & {"内里", "内里裆部"})
        ) and surface not in ("里层", "里绒", "裆部里层"):
            raise ValueError(f"内里必须有里层画面依据，外层或填充物不算 {path}")
        if "内里裆部" in types and surface != "裆部里层":
            raise ValueError(f"缺少裆部里层证据 {path}")
        if item["fleece"] and surface != "里绒":
            raise ValueError(f"需确认可见里绒，不能用普通内里替代 {path}")
        signature = (types, labels(item["lining"], path), labels(item["fleece"], path))
        if seen.setdefault(row["sha256"], signature) != signature:
            raise ValueError(f"相同图片标记不一致，请对照原图 {path}")
        for tag in types:
            found.setdefault(tag, []).append(path)
        for title, key in checks.items():
            marked = labels(item[key], path)
            if not marked.issubset(colors):
                raise ValueError(f"{title}证据中有未登记颜色 {path}")
            for color in sorted(marked):
                by_color[title].setdefault(color, []).append(path)

    pending, color_gaps = [], {}
    if review["lining"] == "no" and is_coat(name):
        pending.append("已按外套逐色核查内里，请更正原记录中的不适用标记")
    if review["fleece"] == "no" and "加绒" in name:
        pending.append("品名含加绒，请核对宣传与里绒展示要求")
    for missing_module in sorted({"主图", "详情"} - modules):
        pending.append(f"未定位{missing_module}，请确认目录或补图")
    if category_hint(name) != category:
        pending.append("品名推断与填写品类不同，请核对分组依据")
    for title, key in checks.items():
        flag = flags[key]
        if flag == "unknown":
            pending.append(f"待确认本款是否要求逐色展示{title}")
        if flag == "yes":
            if not colors:
                pending.append(f"缺少在售颜色清单，无法核对{title}")
            color_gaps[title] = sorted(colors - by_color[title].keys())

    # 团队初筛按展示类型计数。平台普通服饰行只有六种，内里另查。
    threshold = len(allowed) if special else THRESHOLD
    platform_types = allowed[:-1] if group == "服饰" else allowed
    missing = [tag for tag in platform_types if tag not in found]
    key_gaps = [tag for tag in KEYS[group] if tag not in found]
    inconclusive = bool(uncertain) or len(modules) < 2
    if len(modules) == 2 and any(color_gaps.values()):
        risk = "中风险"
    elif inconclusive and (missing or any(color_gaps.values())):
        risk = "待复核"
    elif key_gaps or len(missing) > 3:
        risk = "中风险"
    elif pending:
        risk = "待复核"
    elif missing:
        risk = "低风险"
    else:
        risk = "未发现缺项"
    if not modules:
        coverage = "待复核"
    elif len(found) >= threshold:
        coverage = "达标"
    elif uncertain or len(modules) < 2:
        coverage = "待复核"
    else:
        coverage = "不足"
    return {
        "code": code,
        "name": name,
        "category": category,
        "coverage": coverage,
        "reviewed": len(pool) - len(excluded),
        "excluded": excluded,
        "found": {tag: found[tag] for tag in allowed if tag in found},
        "missing": missing,
        "inconclusive": inconclusive,
        "key_gaps": key_gaps,
        "threshold": threshold,
        "risk": risk,
        "requirements": flags,
        "special": special,
        "by_color": by_color,
        "color_gaps": color_gaps,
        "uncertain": uncertain,
        "pending": pending,
    }


def markdown(result, review):
    """写出可放入逐款报告的段落，交付时再嵌入对应原图。"""

    def listing(items):
        return "、".join(items) or "无"

    def evidence(path):
        return f"{path}（{review['images'][path]['note']}）"

    count = len(result["found"])
    threshold = result["threshold"]
    group = result["special"] or result["category"]
    action = "待核实，确认缺失后补图" if result["inconclusive"] else "缺失，建议补图"
    lines = [
        f"## 唯品会图片类型检查 · {result['code']} {result['name']}",
        f"品类为{group}，主图和详情共检查 {result['reviewed']} 张。",
        review["basis"],
        f"初筛{result['coverage']}，确认 {count} 种，目标 {threshold} 种。仅作原包预查。",
        f"已找到 {listing(result['found'])}",
        f"按品类表预估 {result['risk']}，未确认 {len(result['missing'])} 种。以平台实际审核为准。",
        f"关键图缺口 {listing(result['key_gaps'])}",
    ]
    if result["color_gaps"] and any(result["color_gaps"].values()):
        lines.append(
            "逐色证据不足，优先核实下列颜色并补图。图位为面料&内里图 411–415。"
        )
    if result["special"]:
        lines.append("特殊品类按表单列，管控时间标注为 2027 年 1 月。")
    for tag in result["missing"]:
        lines.append(f"- {tag} · {action}")
    if count < threshold and result["coverage"] == "不足":
        lines.append(f"至少补 {threshold - count} 种不同展示，优先补关键图。")
    for tag, paths in result["found"].items():
        lines.append(f"- {tag} · {evidence(paths[0])}")
    for title, key in (("内里", "lining"), ("里绒", "fleece")):
        scope = {"yes": "适用", "no": "不适用", "unknown": "适用性待确认"}[
            result["requirements"][key]
        ]
        lines.append(f"### 逐色{title} · {scope}")
        if result["requirements"][key] != "no":
            for color in review["colors"]:
                paths = result["by_color"][title].get(color)
                action = (
                    evidence(paths[0])
                    if paths
                    else (
                        "未找到已确认的证据，请核实或补图"
                        if scope == "适用"
                        else "未确认，请先核实，适用时补图"
                    )
                )
                lines.append(f"- {color} · {action}")
    for reason in result["pending"]:
        lines.append(f"- 待补证 · {reason}")
    for path in result["uncertain"]:
        lines.append(f"- 待复核 · {evidence(path)}")
    for path in result["excluded"]:
        lines.append(f"- 未纳入 · {evidence(path)}")
    return "\n\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument(
        "--init", action="store_true", help="新建逐图记录，不覆盖已有文件"
    )
    parser.add_argument("--code", required=True, help="当前款货号")
    parser.add_argument("--name", help="初始化时填写当前款品名")
    args = parser.parse_args()
    folder = args.inventory.parent
    path = folder / "vip-review.json"
    try:
        with args.inventory.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        if args.init:
            if not args.name:
                parser.error("--init 需要 --name")
            data = template(rows, args.code, args.name)
            with path.open("x", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False, indent=2)
            print(f"待复核 {len(data['images'])} 张，记录文件 {path}")
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        reference = folder / "reference-data" / "base-reference-data.json"
        sku_records = []
        if reference.is_file():
            product = json.loads(reference.read_text(encoding="utf-8"))
            if product["product_code"] != args.code:
                raise ValueError("参考资料的货号与当前货号不一致")
            sku_records = product["records"]["sku_external"]
        result = evaluate(rows, data, args.code, sku_records)
        report = markdown(result, data)
        (folder / "vip-summary.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (folder / "vip-report.md").write_text(report, encoding="utf-8")
        print(report)
    except (ValueError, KeyError, OSError, TypeError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
