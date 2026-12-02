"""把「有判据 + ≥5 张图」的子项全部写进 pilot_check_items.yaml（一次全开）。

门槛只保留两条硬条件：①判据存在 ②样本 ≥5（否则单测结果无统计意义）。
max_calls_per_frame 随子项数放大，等于取消单帧调用上限这道闸。
"""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path("/Users/nanyu/Documents/AI/AI项目/化工巡检")
PILOT = ROOT / "产品代码/数据与知识/config" / "pilot_check_items.yaml"
CATALOG = ROOT / "产品代码/数据与知识/config" / "sub_items_catalog.yaml"
CRIT = ROOT / "产品代码/数据与知识/config" / "baseline_criteria.yaml"
COVERAGE = ROOT / "本地私有" / "运行数据" / "data" / "eval" / "coverage.csv"
MIN_IMAGES = 5

catalog = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
crit = yaml.safe_load(CRIT.read_text(encoding="utf-8"))
crit_subs = set((crit.get("sub_items") or {}))

counts = {}
with COVERAGE.open(encoding="utf-8-sig") as fh:
    for r in csv.DictReader(fh):
        counts[r["sub_code"]] = int(r["唯一图数"])

by_item: dict[str, list[str]] = defaultdict(list)
item_name: dict[str, str] = {}
for item in catalog["items"]:
    code = str(item["code"])
    item_name[code] = str(item["name"])
    for sub in item["sub_items"]:
        s = str(sub["code"])
        if s in crit_subs and counts.get(s, 0) >= MIN_IMAGES:
            by_item[code].append(s)

pilot = yaml.safe_load(PILOT.read_text(encoding="utf-8"))
anchors = {str(it["code"]): it.get("anchor") for it in pilot.get("items", [])}
items = []
for code in sorted(by_item, key=lambda c: int(c.split("-")[1])):
    subs = by_item[code]
    items.append({
        "code": code,
        "anchor": anchors.get(code) or item_name.get(code, code),
        "sub_items": subs,
    })

total = sum(len(i["sub_items"]) for i in items)
pilot["version"] = "2026-11-20.pilot.3"
pilot["items"] = items
pilot["max_calls_per_frame"] = total + 1
PILOT.write_text(
    "# 45 项试点：有判据 + ≥5 张图的子项全开（2026-11-20）\n"
    "# 草稿判据已合并进 baseline_criteria.yaml，逐批验证后再精简\n"
    + yaml.safe_dump(pilot, allow_unicode=True, sort_keys=False, width=100),
    encoding="utf-8",
)
print(f"启用 {len(items)} 个大类 / {total} 个子项，max_calls_per_frame={total + 1}")
for i in items:
    print(f"  {i['code']} {i['anchor'][:16]}: {len(i['sub_items'])} 项")
