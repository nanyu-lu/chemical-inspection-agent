"""把 DB 里同帧的多条隐患事件导成「是否同一处」的待标定表，并做阈值扫描。

用法：
    # 1) 导出候选框对（人工只需填 same_spot 列 0/1）
    uv run python 产品代码/数据与知识/scripts/data/calibrate_dedupe.py export --db data/app.db --out /tmp/pairs.csv
    # 2) 有标注后扫描阈值
    uv run python 产品代码/数据与知识/scripts/data/calibrate_dedupe.py sweep --pairs /tmp/pairs.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def bbox_iou(a: list[float], b: list[float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def bbox_contain(a: list[float], b: list[float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    small = min(area_a, area_b)
    return inter / small if small > 0 else 0.0


def load_events(db: Path) -> list[dict]:
    """从 events 表取「有 bbox 的隐患事件」，按 frame 分组。"""
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    cols = {r["name"] for r in con.execute("PRAGMA table_info(events)")}
    bbox_col = "bbox_json" if "bbox_json" in cols else ("bbox" if "bbox" in cols else None)
    if bbox_col is None:
        print("events 表没有 bbox 列（期望 bbox_json）")
    rows = con.execute(
        "SELECT event_id, frame_id, sub_item_code, check_item_code, confidence, "
        f"{bbox_col or 'NULL'} AS bbox, reason FROM events "
        "WHERE is_hazard=1"
    ).fetchall()
    con.close()
    out = []
    for r in rows:
        raw = r["bbox"]
        if raw in (None, "", "null"):
            continue
        try:
            box = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            continue
        # bbox_json 存的是 detections 列表：[{"bbox": [x1,y1,x2,y2], ...}, ...]
        if isinstance(box, list) and box and isinstance(box[0], dict):
            with_box = [d for d in box if isinstance(d, dict) and d.get("bbox")]
            if not with_box:
                continue
            box = with_box[0]["bbox"]
        if isinstance(box, dict):
            box = box.get("bbox") or box.get("box")
        if not isinstance(box, list) or len(box) != 4:
            continue
        out.append({**dict(r), "bbox": [float(v) for v in box]})
    return out


def cmd_export(args) -> int:
    events = load_events(Path(args.db))
    by_frame: dict[str, list[dict]] = {}
    for e in events:
        by_frame.setdefault(e["frame_id"], []).append(e)
    rows = []
    for frame, items in by_frame.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                iou = bbox_iou(a["bbox"], b["bbox"])
                if iou < 0.05:      # 几乎不相交的不用人看
                    continue
                rows.append({
                    "frame_id": frame,
                    "sub_a": a["sub_item_code"], "sub_b": b["sub_item_code"],
                    "conf_a": a["confidence"], "conf_b": b["confidence"],
                    "iou": round(iou, 3),
                    "contain": round(bbox_contain(a["bbox"], b["bbox"]), 3),
                    "bbox_a": a["bbox"], "bbox_b": b["bbox"],
                    "reason_a": (a["reason"] or "")[:40],
                    "reason_b": (b["reason"] or "")[:40],
                    "same_spot": "",     # ← 人工填 1 / 0
                })
    out = Path(args.out)
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["frame_id"])
        w.writeheader()
        w.writerows(rows)
    print(f"导 {len(rows)} 对（跨 {len(by_frame)} 帧）→ {out}")
    return 0


def cmd_sweep(args) -> int:
    with open(args.pairs, encoding="utf-8-sig") as fh:
        rows = [r for r in csv.DictReader(fh) if r["same_spot"] in {"0", "1"}]
    if not rows:
        print("还没有标注：先在 same_spot 列填 1（同一处）/ 0（不同处）")
        return 1
    pos = sum(1 for r in rows if r["same_spot"] == "1")
    print(f"样本 {len(rows)} 对，其中同一处 {pos} 对")
    print(f"{'iou':>5} {'contain':>8} {'TP':>3} {'FP':>3} {'FN':>3} {'P':>6} {'R':>6} {'F1':>6}")
    best = None
    for iou_t in [0.3, 0.4, 0.5, 0.6, 0.7]:
        for cn_t in [0.0, 0.6, 0.7, 0.8]:
            tp = fp = fn = 0
            for r in rows:
                pred = (float(r["iou"]) >= iou_t) or (cn_t > 0 and float(r["contain"]) >= cn_t)
                truth = r["same_spot"] == "1"
                if pred and truth:
                    tp += 1
                elif pred and not truth:
                    fp += 1
                elif truth and not pred:
                    fn += 1
            p = tp / (tp + fp) if tp + fp else 0.0
            rc = tp / (tp + fn) if tp + fn else 0.0
            f1 = 2 * p * rc / (p + rc) if p + rc else 0.0
            print(f"{iou_t:>5} {cn_t:>8} {tp:>3} {fp:>3} {fn:>3} "
                  f"{p:>6.2f} {rc:>6.2f} {f1:>6.2f}")
            if best is None or f1 > best[0]:
                best = (f1, iou_t, cn_t)
    print(f"\n最优：F1={best[0]:.2f} @ iou={best[1]}, contain={best[2]}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="bbox 判重阈值标定")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="从 DB 导出候选框对")
    e.add_argument("--db", default=str(ROOT / "本地私有" / "运行数据" / "data" / "app.db"))
    e.add_argument("--out", default="/tmp/dedupe_pairs.csv")
    e.set_defaults(func=cmd_export)
    s = sub.add_parser("sweep", help="按人工标注扫描阈值")
    s.add_argument("--pairs", required=True)
    s.set_defaults(func=cmd_sweep)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
