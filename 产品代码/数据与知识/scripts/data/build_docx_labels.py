"""用业主文档正文（隐患内容）给第 4/5 批打标签，产出 labels.csv + 复核表。

为什么用正文：业主明确「手册内部序号与问题清单无对应关系」，而正文写清了缺陷现象，
是这批数据唯一可靠的标签来源。实测「只看图猜」与文档真值一致率只有 29%，不能自动标注。
推理阶段另有一条纪律：模型不许读图内的烧录文字（见 check_items.py 看图纪律第 2 条）。

匹配用 IDF 加权 bigram：内容与子项名/判据共有的罕见词权重更高。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import math
import re
from collections import Counter
from pathlib import Path

import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parents[4]
DATA = ROOT / "本地私有" / "运行数据" / "data" / "datasets" / "local" / "45项"
CATALOG = ROOT / "产品代码/数据与知识/config" / "sub_items_catalog.yaml"
BATCHES = ["第四批-石油化工专篇", "第五批-精细化工专篇"]
LOW = 0.22   # 低于此分：标「待人工指定」
HIGH = 0.40  # 高于此分：标「较可信」


def bigrams(text: str) -> set[str]:
    text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def load_catalog() -> list[dict]:
    doc = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    rows = []
    for item in doc["items"]:
        for sub in item["sub_items"]:
            rows.append({
                "item_code": str(item["code"]),
                "item_name": str(item["name"]),
                "sub_code": str(sub["code"]),
                "sub_name": str(sub["name"]),
                "criteria": str(sub.get("criteria") or ""),
            })
    return rows


def build_idf(catalog: list[dict]) -> dict[str, float]:
    df: Counter[str] = Counter()
    for row in catalog:
        toks = bigrams(row["sub_name"] + row["criteria"])
        df.update(toks)
    n = len(catalog)
    return {tok: math.log((n + 1) / (cnt + 1)) + 1.0 for tok, cnt in df.items()}


def score(content: str, row: dict, idf: dict[str, float]) -> float:
    """内容命中子项名权重高、命中判据权重低。"""
    target = bigrams(content)
    if not target:
        return 0.0
    name_t = bigrams(row["sub_name"])
    crit_t = bigrams(row["criteria"])
    total_w = sum(idf.get(t, 1.0) for t in target)
    if total_w <= 0:
        return 0.0
    hit_name = sum(idf.get(t, 1.0) for t in target & name_t)
    hit_crit = sum(idf.get(t, 1.0) for t in target & (crit_t - name_t))
    return round((hit_name * 1.0 + hit_crit * 0.35) / total_w, 3)


def best_match(content: str, catalog: list[dict], idf: dict[str, float]) -> tuple[dict | None, float]:
    best, best_score = None, 0.0
    for row in catalog:
        s = score(content, row, idf)
        if s > best_score:
            best, best_score = row, s
    return best, best_score


def sha1_of(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description="用文档正文给 4/5 批打标签")
    ap.add_argument("--batches", nargs="*", default=BATCHES)
    args = ap.parse_args()

    catalog = load_catalog()
    idf = build_idf(catalog)
    review_rows: list[dict] = []

    for batch in args.batches:
        batch_dir = DATA / batch
        rows = list(csv.DictReader((batch_dir / "index.csv").open(encoding="utf-8-sig")))
        labels = batch_dir / "labels.csv"
        with labels.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["file", "item_code", "sub_code", "expected_present", "expected_undecidable",
                        "source", "license", "note", "width", "height", "sha1",
                        "match_score", "label_status", "review_sub"])
            for r in rows:
                name = Path(r["file"]).name
                path = batch_dir / "images" / name
                with Image.open(path) as img:
                    width, height = img.size
                is_hazard = 1 if r["role"] == "hazard" else 0
                match, s = best_match(r["content"], catalog, idf)
                if match and s >= HIGH:
                    status = "较可信"
                elif match and s >= LOW:
                    status = "待确认"
                else:
                    match, status = None, "待人工指定"
                w.writerow([
                    name,
                    match["item_code"] if match else "",
                    match["sub_code"] if match else "",
                    is_hazard, 0,
                    "业主训练文档正文", "internal_only", r["content"][:80],
                    width, height, sha1_of(path),
                    s, status, "",
                ])
                review_rows.append({
                    "batch": batch, "file": f"images/{name}", "role": r["role"],
                    "content": r["content"], "score": s, "status": status,
                    "suggest_sub": match["sub_code"] if match else "",
                    "suggest_name": match["sub_name"] if match else "",
                })
        stat = Counter(row["status"] for row in review_rows if row["batch"] == batch)
        print(f"[{batch}] {len(rows)} 张 → {labels}")
        print(f"          {dict(stat)}")

    review_rows.sort(key=lambda r: (r["score"], r["batch"]))
    out = DATA / "_复核表-训练文档.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["batch", "file", "role", "status", "score",
                                           "suggest_sub", "suggest_name", "content",
                                           "review_sub", "review_note"])
        w.writeheader()
        for r in review_rows:
            w.writerow({**r, "review_sub": "", "review_note": ""})
    print(f"\n复核表（低分在前）→ {out}  {len(review_rows)} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
