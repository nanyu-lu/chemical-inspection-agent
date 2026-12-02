"""读 results_batch.csv / results_open.csv，出分层口径的评测报告。

三层口径（避免把「超纲没判据」算成模型笨）：
    ① 启用范围内（9 子项）：召回
    ② 范围外正样本：模型有没有「反应」（命中任一子项 或 触发清单外通道）
    ③ 负样本（正确示例）：误报率

用法：uv run python 产品代码/数据与知识/scripts/eval/summarize_eval.py
产物：data/eval/report.md
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path

from chem_inspect.check_items import load_pilot_check_items

ROOT = Path("/Users/nanyu/Documents/AI/AI项目/化工巡检")
EVAL = ROOT / "本地私有" / "运行数据" / "data" / "eval"


def load_rows(name: str) -> list[dict]:
    path = EVAL / name
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def preds(row: dict) -> list[str]:
    return [p for p in (row.get("pred") or "").split(",") if p.strip()]


def pct(a: int, b: int) -> str:
    return f"{a / b * 100:.1f}%" if b else "—"


def main() -> int:
    pilot = load_pilot_check_items(ROOT / "产品代码/数据与知识/config")
    enabled = {s.sub_code for s in pilot.specs} if pilot else set()
    rows = load_rows("results_batch.csv")
    opens = load_rows("results_open.csv")
    if not rows:
        print("还没有 results_batch.csv")
        return 1

    lines = ["# 全量评测报告", "",
             f"- 评测帧数：{len(rows)}（启用子项 {len(enabled)} 个：{', '.join(sorted(enabled))}）",
             f"- 失败帧：{sum(1 for r in rows if r.get('error'))}", ""]

    # ① 启用范围内
    in_scope = [r for r in rows if r["present_gt"] == "1" and r["sub_gt"] in enabled]
    per_sub: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in in_scope:
        hit = r["sub_gt"] in preds(r)
        per_sub[r["sub_gt"]][0] += 1
        per_sub[r["sub_gt"]][1] += 1 if hit else 0
    hit_all = sum(v[1] for v in per_sub.values())
    lines += ["## ① 启用范围内召回", "",
              f"命中 {hit_all}/{len(in_scope)}（{pct(hit_all, len(in_scope))}）", "",
              "| 子项 | 样本 | 命中 | 召回 |", "|---|---|---|---|"]
    for sub in sorted(per_sub):
        n, h = per_sub[sub]
        lines.append(f"| {sub} | {n} | {h} | {pct(h, n)} |")

    # ② 范围外
    out_scope = [r for r in rows if r["present_gt"] == "1" and r["sub_gt"] not in enabled]
    replied = sum(1 for r in out_scope if preds(r))
    other_hit = sum(1 for r in out_scope if (r.get("other") or "").strip())
    any_reply = sum(1 for r in out_scope if preds(r) or (r.get("other") or "").strip())
    lines += ["", "## ② 范围外正样本（无判据的那些子项）", "",
              f"共 {len(out_scope)} 张：",
              f"- 命中清单内任一子项：{replied}（{pct(replied, len(out_scope))}）",
              f"- 触发清单外通道：{other_hit}（{pct(other_hit, len(out_scope))}）",
              f"- 至少有一个反应：**{any_reply}（{pct(any_reply, len(out_scope))}）**", ""]

    # ③ 负样本
    negs = [r for r in rows if r["present_gt"] == "0"]
    fp = [r for r in negs if preds(r)]
    lines += ["## ③ 负样本误报", "",
              f"误报 {len(fp)}/{len(negs)}（**{pct(len(fp), len(negs))}**）", ""]
    by_batch: Counter[str] = Counter()
    fp_batch: Counter[str] = Counter()
    for r in negs:
        b = r["path"].split("/")[0]
        by_batch[b] += 1
        if preds(r):
            fp_batch[b] += 1
    if by_batch:
        lines += ["| 批次 | 负样本 | 误报 | 误报率 |", "|---|---|---|---|"]
        for b, n in by_batch.most_common():
            lines.append(f"| {b} | {n} | {fp_batch[b]} | {pct(fp_batch[b], n)} |")

    # ④ A/C 对比
    if opens:
        top1 = sum(1 for r in opens if r["present_gt"] == "1" and r["sub_gt"]
                   and r["sub_gt"] == (preds(r) or [""])[0])
        top3 = sum(1 for r in opens if r["present_gt"] == "1" and r["sub_gt"]
                   and r["sub_gt"] in preds(r))
        pos = sum(1 for r in opens if r["present_gt"] == "1" and r["sub_gt"])
        oneg = [r for r in opens if r["present_gt"] == "0"]
        ofp = sum(1 for r in oneg if preds(r))
        lines += ["", "## ④ 开放集（C 模式）对比", "",
                  f"- 正样本 top1 命中 {top1}/{pos}（{pct(top1, pos)}）",
                  f"- 正样本 top3 命中 {top3}/{pos}（{pct(top3, pos)}）",
                  f"- 负样本误报 {ofp}/{len(oneg)}（{pct(ofp, len(oneg))}）", ""]

    report = EVAL / "report.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\n→ {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
