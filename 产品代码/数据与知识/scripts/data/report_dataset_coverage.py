"""生成 45 项数据集覆盖表（第一批 + 第二批合并）。

输出 ``data/eval/45项_覆盖表.csv``，每行一个检查项：

- ``images`` / ``unique_images``：图片数 / 去重后图片数
- ``subs_with_images`` / ``catalog_sub_item_count``：有图子条目数 / 该类子条目总数
- ``marked_images``：带人工标注（红圈/水印）的图片数
- ``quality_ok``：通过质量门禁的图片数
- ``missing_subs``：还没有图的子条目编号（截断到前 12 个）

用法：``python 产品代码/数据与知识/scripts/data/report_dataset_coverage.py``
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[4]
EVAL_DIR = ROOT / "本地私有" / "运行数据" / "data" / "eval"
OUT = EVAL_DIR / "45项_覆盖表.csv"
CHECK_ITEMS = ROOT / "产品代码/数据与知识/config" / "check_items.yaml"
CATALOG = ROOT / "产品代码/数据与知识/config" / "sub_items_catalog.yaml"
BATCHES = ("第一批", "第二批")

FIELDNAMES = [
    "item_code",
    "item_name",
    "images",
    "unique_images",
    "subs_with_images",
    "catalog_sub_item_count",
    "marked_images",
    "quality_ok",
    "missing_sub_count",
    "missing_subs",
]


def load_batch_rows(batch: str) -> list[dict[str, str]]:
    path = EVAL_DIR / f"45项_{batch}_manifest.csv"
    if not path.exists():
        print(f"警告：缺少 {path.name}，跳过")
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_catalog() -> tuple[dict[str, str], dict[str, list[str]]]:
    data = yaml.safe_load(CATALOG.read_text(encoding="utf-8")) or {}
    names: dict[str, str] = {}
    subs: dict[str, list[str]] = {}
    for item in data.get("items", []):
        code = str(item["code"])
        names[code] = str(item.get("name", code))
        subs[code] = [str(s["code"]) for s in item.get("sub_items", [])]
    return names, subs


def main() -> int:
    names, catalog_subs = load_catalog()
    stats: dict[str, dict[str, Any]] = {
        code: {
            "images": 0,
            "sha1": set(),
            "subs": set(),
            "marked": 0,
            "quality_ok": 0,
        }
        for code in names
    }

    for batch in BATCHES:
        for row in load_batch_rows(batch):
            code = row.get("item_code", "")
            if code not in stats:
                continue
            entry = stats[code]
            entry["images"] += 1
            if row.get("sha1"):
                entry["sha1"].add(row["sha1"])
            if row.get("sub_code"):
                entry["subs"].add(str(row["sub_code"]))
            # 第一批清单没有 has_marker / quality_ok 字段：按「已知带标注」计入
            marker = row.get("has_marker")
            entry["marked"] += int(marker) if marker not in (None, "") else 1
            quality = row.get("quality_ok")
            entry["quality_ok"] += int(quality) if quality not in (None, "") else 1

    rows: list[dict[str, Any]] = []
    for code, entry in stats.items():
        all_subs = catalog_subs.get(code, [])
        missing = [s for s in all_subs if s not in entry["subs"]]
        rows.append(
            {
                "item_code": code,
                "item_name": names[code],
                "images": entry["images"],
                "unique_images": len(entry["sha1"]),
                "subs_with_images": len(entry["subs"]),
                "catalog_sub_item_count": len(all_subs),
                "marked_images": entry["marked"],
                "quality_ok": entry["quality_ok"],
                "missing_sub_count": len(missing),
                "missing_subs": ",".join(missing[:12]),
            }
        )

    rows.sort(key=lambda r: (-int(r["images"]), str(r["item_code"])))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)

    total_images = sum(int(r["images"]) for r in rows)
    total_unique = sum(int(r["unique_images"]) for r in rows)
    items_with = sum(1 for r in rows if int(r["images"]) > 0)
    subs_with = sum(int(r["subs_with_images"]) for r in rows)
    total_subs = sum(int(r["catalog_sub_item_count"]) for r in rows)
    marked = sum(int(r["marked_images"]) for r in rows)
    quality_ok = sum(int(r["quality_ok"]) for r in rows)

    print(f"总图片 {total_images} 张（去重后约 {total_unique} 张）")
    print(f"覆盖检查项：{items_with}/{len(rows)}")
    print(f"覆盖子条目：{subs_with}/{total_subs}（{subs_with / max(1, total_subs):.1%}）")
    print(f"带人工标注：{marked}/{total_images}（{marked / max(1, total_images):.1%}）")
    print(f"质量合格：{quality_ok}/{total_images}")
    print(f"覆盖表：{OUT}")
    print("\nTop 10：")
    for r in rows[:10]:
        print(
            f"  {r['item_code']} {r['item_name'][:10]:<12} "
            f"图 {r['images']:>3}  子条目 {r['subs_with_images']:>2}/{r['catalog_sub_item_count']:<3} "
            f"带标注 {r['marked_images']:>3}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())