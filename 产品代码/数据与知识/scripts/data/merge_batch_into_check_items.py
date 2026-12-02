"""把新入库批次的子条目合并进 ``产品代码/数据与知识/config/check_items.yaml``（只登记，不启用）。

规则：
- 只新增 ``check_items.yaml`` 里没有的子条目，已有条目一律不覆盖；
- 新增项 ``enabled`` 继承 item 级别（默认 false），判据仍需人工补齐；
- 记录来源目录、图片数、带标注数、质量合格数，便于判断是否够格进试点。

用法：
    python 产品代码/数据与知识/scripts/data/merge_batch_into_check_items.py --batch 第二批
    python 产品代码/数据与知识/scripts/data/merge_batch_into_check_items.py --batch 第一批 --batch 第二批 --dry-run
"""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[4]
CHECK_ITEMS = ROOT / "产品代码/数据与知识/config" / "check_items.yaml"
EVAL_DIR = ROOT / "本地私有" / "运行数据" / "data" / "eval"


def manifest_path(batch: str) -> Path:
    return EVAL_DIR / f"45项_{batch}_manifest.csv"


def load_batch(batch: str) -> dict[str, dict[str, Any]]:
    """按子条目聚合：图片数 / 来源目录 / 带标注数 / 质量合格数。"""
    path = manifest_path(batch)
    if not path.exists():
        raise SystemExit(f"找不到清单：{path}")
    agg: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"folders": set(), "images": 0, "marker": 0, "quality_ok": 0}
    )
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            code = str(row.get("sub_code", "")).strip()
            if not code:
                continue
            entry = agg[code]
            entry["folders"].add(str(row.get("folder", "")))
            entry["images"] += 1
            marker = row.get("has_marker")
            if marker is not None and str(marker).isdigit():
                entry["marker"] += int(str(marker))
            else:  # 第一批没有 has_marker 字段，按「已知带红圈/水印」处理
                entry["marker"] += 1
            quality = row.get("quality_ok")
            if quality is not None and str(quality).isdigit():
                entry["quality_ok"] += int(str(quality))
            else:
                entry["quality_ok"] += 1
    return agg


def merge(batches: list[str], *, dry_run: bool) -> int:
    doc = yaml.safe_load(CHECK_ITEMS.read_text(encoding="utf-8"))
    items = {item["code"]: item for item in doc.get("items", [])}
    catalog_owner, catalog_name = load_catalog_map()

    per_batch = {batch: load_batch(batch) for batch in batches}
    added: list[str] = []
    enriched: list[str] = []

    for batch, agg in per_batch.items():
        for code, entry in sorted(agg.items()):
            owner = None
            for item in doc.get("items", []):
                for sub in item.get("sub_items", []):
                    if str(sub.get("code")) == code:
                        owner = (item, sub)
                        break
                if owner:
                    break

            if owner is None:
                item_code = catalog_owner.get(code)
                match = items.get(item_code) if item_code else None
                if match is None:
                    print(f"  跳过 {code}：catalog 里找不到归属项")
                    continue
                match.setdefault("sub_items", []).append(
                    {
                        "code": code,
                        "name": catalog_name.get(code, ""),
                        "source_folder": min(entry["folders"]),
                        "images": entry["images"],
                        "batches": [batch],
                        "has_marker": entry["marker"],
                        "quality_ok": entry["quality_ok"],
                        "secondary_codes": [],
                    }
                )
                added.append(f"{match['code']}/{code}")
                continue

            item, sub = owner
            sub.setdefault("batches", [])
            if batch not in sub["batches"]:
                sub["batches"] = sorted({*sub.get("batches", []), batch})
                sub["images"] = int(sub.get("images", 0)) + entry["images"]
                sub["has_marker"] = int(sub.get("has_marker", 0)) + entry["marker"]
                sub["quality_ok"] = int(sub.get("quality_ok", 0)) + entry["quality_ok"]
                enriched.append(f"{item['code']}/{code}")

    for item in doc.get("items", []):
        if item.get("sub_items"):
            item["sub_items"].sort(
                key=lambda s: [int(p) if p.isdigit() else p for p in str(s["code"]).split(".")]
            )

    doc["updated_at"] = date.today().isoformat()
    doc["note"] = (
        "items 里的 sub_items 只列「有图」的子条目（enabled 默认 false）；"
        "578 条完整判据在 catalog_ref 指向的目录文件里。"
        "has_marker=含人工红圈/水印的图片数，quality_ok=通过质量门禁的图片数。"
    )

    print(f"新增子条目 {len(added)} 个，补全已有 {len(enriched)} 个")
    for code in added[:40]:
        print("  +", code)
    if len(added) > 40:
        print(f"  ... 其余 {len(added) - 40} 个省略")

    if dry_run:
        print("dry-run：未写回文件")
        return 0

    CHECK_ITEMS.write_text(
        yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    print(f"已写入：{CHECK_ITEMS}")
    return 0


def _catalog_subs(item: dict[str, Any]) -> list[dict[str, Any]]:
    return list(item.get("sub_items", []))


def load_catalog_map() -> tuple[dict[str, str], dict[str, str]]:
    """子条目编号 → 归属检查项 code；子条目编号 → 子条目名称。"""
    path = ROOT / "产品代码/数据与知识/config" / "sub_items_catalog.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    owner: dict[str, str] = {}
    names: dict[str, str] = {}
    for item in data.get("items", []):
        for sub in item.get("sub_items", []):
            code = str(sub.get("code", ""))
            if not code:
                continue
            owner[code] = str(item.get("code"))
            names[code] = str(sub.get("name", "")).rstrip("；;")
    return owner, names


def main() -> int:
    parser = argparse.ArgumentParser(description="把批次数据登记进 check_items.yaml")
    parser.add_argument("--batch", action="append", required=True, help="批次名，如 第一批")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return merge(args.batch, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())