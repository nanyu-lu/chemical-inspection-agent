"""全量评测：1570 张图 × 现有子项（A 合并提问）+ 开放集覆盖（C）。

A 模式（batch）：每张图 1 次预筛 + 命中大类的子项合并成 1 次调用；
C 模式（open）：每张图 1 次自由描述 → 文本匹配 586 条目录取候选。

产物（data/eval/）：
    results_A.csv / results_C.csv   每张图一行（可断点续跑）
    summary_A.md  / summary_C.md    按子项与负样本汇总

用法：
    uv run python 产品代码/数据与知识/scripts/eval/eval_all.py --mode batch --limit 20    # 试点
    uv run python 产品代码/数据与知识/scripts/eval/eval_all.py --mode batch               # 全量
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import yaml

from chem_inspect import imaging
from chem_inspect.check_items import build_prescreen_prompt, load_pilot_check_items
from chem_inspect.pipeline import parse_prescreen_output
from chem_inspect.service import build_client
from chem_inspect.settings import Settings

ROOT = Path("/Users/nanyu/Documents/AI/AI项目/化工巡检")
DATA = ROOT / "本地私有" / "运行数据" / "data" / "datasets" / "local" / "45项"
EVAL = ROOT / "本地私有" / "运行数据" / "data" / "eval"
LONG_SIDE = 1280
CRIT = yaml.safe_load((ROOT / "产品代码/数据与知识/config/baseline_criteria.yaml").read_text(encoding="utf-8"))
CRITERIA = CRIT.get("sub_items") or {}

MULTI_PROMPT = """你是化工巡检图像判定器。一次判断下面 {n} 个子项，**每个子项独立给结论**。

【判据】
{specs}

【看图纪律】
1. 图片可能带人工红圈、箭头、白底红字说明或水印：这些都不是判据，只描述你自己看到的实体状态。
2. 拿不准就给 present=false + undecidable=true，并在 evidence 写清原因。
3. confidence 是真实把握（0~1），不要照抄示例值。
4. bbox 用 0~1000 相对坐标框住缺陷本体；给不出就写 null。

【输出】只输出一行 JSON，items 必须覆盖上面每一个编号：
{{"items": [{{"code": "6.11", "present": false, "confidence": 0.0, "evidence": "", "bbox": null, "undecidable": false}}]}}
"""

OPEN_PROMPT = """看图，用一句话写清：画面里是什么设备/部位 + 你看到的异常（没有异常就写"未见异常"）。

纪律：不要读图上文字、白底红字、红圈、水印，只描述你亲眼看到的实体状态。

只输出一行 JSON：{"device": "", "abnormal": ""}
"""


def bigrams(text: str) -> set[str]:
    text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def load_catalog() -> list[tuple[str, str, str, str]]:
    doc = yaml.safe_load((ROOT / "产品代码/数据与知识/config/sub_items_catalog.yaml").read_text(encoding="utf-8"))
    return [(str(it["code"]), str(it["name"]), str(s["code"]), str(s["name"]))
            for it in doc["items"] for s in it["sub_items"]]


def spec_block(specs) -> str:
    lines = []
    for s in specs:
        crit = CRITERIA.get(s.sub_code) or {}
        lines.append(f"- {s.sub_code} {s.sub_name}")
        if crit.get("criteria"):
            lines.append(f"  判据：{' '.join(str(crit['criteria']).split())[:220]}")
        if crit.get("boundary"):
            lines.append(f"  边界：{' '.join(str(crit['boundary']).split())[:160]}")
    return "\n".join(lines)


def select_image(row: dict, use_clean: bool) -> Path:
    if use_clean and row.get("clean_path"):
        return DATA / row["clean_path"]
    return DATA / row["rel_path"]


def run_batch_frame(client, settings, pilot, row, img_path: Path) -> dict:
    """A 模式：1 次预筛 + 命中大类的子项合并 1 次调用。"""
    img = imaging.load_image(img_path.read_bytes())
    payload = imaging.to_jpeg(imaging.resize_long_side(img, LONG_SIDE))
    out = {"path": str(row["rel_path"]), "sub_gt": row["sub_code"],
           "present_gt": row["present"], "split": row["split"],
           "calls": 0, "pred": "", "other": "", "steps": "", "error": ""}
    t0 = time.perf_counter()
    try:
        res = client.chat_vision(payload, build_prescreen_prompt(pilot.prescreen_anchors),
                                 model=settings.active_vision_model, json_mode=True)
        out["calls"] += 1
        pre = parse_prescreen_output(res.text)
        present = {i.code for i in pre.items if i.present}
        out["steps"] = "pre:" + ",".join(sorted(present))
        if pre.other_present:
            out["other"] = pre.other_desc.strip()[:120]
        specs = [s for s in pilot.specs if s.item_code in present]
        if specs:
            prompt = MULTI_PROMPT.format(n=len(specs), specs=spec_block(specs))
            res2 = client.chat_vision(payload, prompt, model=settings.active_vision_model,
                                      json_mode=True)
            out["calls"] += 1
            data = json.loads(res2.text.strip().strip("`").removeprefix("json"))
            hits = []
            for it in data.get("items", []):
                code = str(it.get("code") or "").strip()
                if it.get("present") and float(it.get("confidence") or 0) >= settings.conf_drop:
                    hits.append(code)
            out["pred"] = ",".join(hits)
    except Exception as exc:  # noqa: BLE001 - 单帧失败不影响整批
        out["error"] = f"{type(exc).__name__}: {str(exc)[:100]}"
    out["ms"] = int((time.perf_counter() - t0) * 1000)
    return out


def run_open_frame(client, settings, row, img_path: Path, catalog) -> dict:
    """C 模式：1 次自由描述 → 文本匹配 586 条目录。"""
    img = imaging.load_image(img_path.read_bytes())
    payload = imaging.to_jpeg(imaging.resize_long_side(img, LONG_SIDE))
    out = {"path": str(row["rel_path"]), "sub_gt": row["sub_code"],
           "present_gt": row["present"], "split": row["split"], "calls": 1,
           "desc": "", "pred": "", "error": ""}
    t0 = time.perf_counter()
    try:
        res = client.chat_vision(payload, OPEN_PROMPT, model=settings.active_vision_model,
                                 json_mode=True)
        data = json.loads(res.text.strip().strip("`").removeprefix("json"))
        desc = f"{data.get('device', '')} {data.get('abnormal', '')}".strip()
        out["desc"] = desc[:160]
        target = bigrams(desc)
        scored = []
        for _item, item_name, sub, sub_name in catalog:
            cand = bigrams(sub_name + item_name)
            inter = len(target & cand)
            if inter:
                scored.append((inter / len(cand) * 0.6 + inter / len(target) * 0.4, sub))
        scored.sort(reverse=True)
        out["pred"] = ",".join(s for _s, s in scored[:3])
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {str(exc)[:100]}"
    out["ms"] = int((time.perf_counter() - t0) * 1000)
    return out


def build_extra_specs(codes: list[str], catalog: list[tuple[str, str, str, str]]) -> list:
    """按子项编号构造 SubItemSpec（用于评测时临时启用更多子项，不动生产配置）。"""
    from chem_inspect.check_items import SubItemSpec

    crit_doc = yaml.safe_load(
        (ROOT / "产品代码/数据与知识/config/baseline_criteria.yaml").read_text(encoding="utf-8"))
    crit_by_sub = crit_doc.get("sub_items") or {}
    name_by_sub = {sub: (item, item_name, sub_name)
                   for item, item_name, sub, sub_name in catalog}
    specs = []
    for code in codes:
        body = crit_by_sub.get(code)
        if body is None:
            raise SystemExit(f"{code} 在 baseline_criteria.yaml 里没有判据，无法启用")
        item_code, item_name, sub_name = name_by_sub.get(code, ("", "", code))
        specs.append(SubItemSpec(
            item_code=item_code, item_name=item_name, group="",
            sub_code=code, sub_name=str(body.get("name") or sub_name),
            criteria=_flat(body.get("criteria")), boundary=_flat(body.get("boundary")),
            observation=_flat(body.get("observation")), detection_mode="vl_closeup",
            siblings=tuple(c for c in codes if c != code),
        ))
    return specs


def _flat(value) -> str:
    return " ".join(str(value or "").split())


def main() -> int:
    ap = argparse.ArgumentParser(description="全量评测（A 合并提问 / C 开放集）")
    ap.add_argument("--mode", choices=["batch", "open"], default="batch")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 张（试点）")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--enable", default="", help="额外启用的子项，逗号分隔，如 1.4,2.4")
    ap.add_argument("--tag", default="", help="输出文件后缀，避免覆盖已有结果")
    ap.add_argument("--use-clean", action=argparse.BooleanOptionalAction, default=True,
                    help="用去字版（默认），--no-use-clean 用原图")
    ap.add_argument("--splits", nargs="*", default=["train", "eval", "small", "neg", "smoke"])
    args = ap.parse_args()

    settings = Settings(_env_file=str(ROOT / ".env"))
    client = build_client(settings)
    pilot = load_pilot_check_items(ROOT / "产品代码/数据与知识/config")
    catalog = load_catalog()
    if args.enable:
        extra = [c.strip() for c in args.enable.split(",") if c.strip()]
        have = {s.sub_code for s in pilot.specs}
        merged = list(pilot.specs) + [s for s in build_extra_specs(extra, catalog)
                                      if s.sub_code not in have]
        # 预筛锚点必须一起补：否则新大类过不了预筛，对应子项永远不会被调用
        anchors = dict(pilot.prescreen_anchors)
        item_name = {it: nm for it, nm, _s, _sn in catalog}
        for spec in merged:
            anchors.setdefault(spec.item_code, item_name.get(spec.item_code, spec.item_name))
        pilot = replace(
            pilot,
            specs=tuple(merged),
            max_calls_per_frame=len(merged) + 1,
            prescreen_anchors=tuple(anchors.items()),
        )
        print(f"预筛锚点 {len(anchors)} 个大类")
        print(f"临时启用 {len(merged)} 个子项：{[s.sub_code for s in merged]}")

    with (EVAL / "split.csv").open(encoding="utf-8-sig") as fh:
        rows = [r for r in csv.DictReader(fh) if r["split"] in args.splits]
    suffix = f"_{args.tag}" if args.tag else ""
    out_csv = EVAL / f"results_{args.mode}{suffix}.csv"
    done: set[str] = set()
    if out_csv.exists():
        with out_csv.open(encoding="utf-8-sig") as fh:
            done = {r["path"] for r in csv.DictReader(fh)}
        rows = [r for r in rows if r["rel_path"] not in done]
    if args.limit:
        rows = rows[: args.limit]
    print(f"[{args.mode}] 待跑 {len(rows)} 张（已完成 {len(done)}），并发 {args.workers}，"
          f"去字版={args.use_clean}")

    fields = (["path", "sub_gt", "present_gt", "split", "calls", "pred", "other",
               "steps", "error", "ms"] if args.mode == "batch"
              else ["path", "sub_gt", "present_gt", "split", "calls", "desc",
                    "pred", "error", "ms"])
    new_file = not out_csv.exists()
    fh = out_csv.open("a", encoding="utf-8-sig", newline="")
    w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
    if new_file:
        w.writeheader()

    def work(row: dict) -> dict:
        img_path = select_image(row, args.use_clean)
        if args.mode == "batch":
            return run_batch_frame(client, settings, pilot, row, img_path)
        return run_open_frame(client, settings, row, img_path, catalog)

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for i, res in enumerate(pool.map(work, rows), 1):
            w.writerow(res)
            fh.flush()
            if i % 20 == 0:
                el = time.time() - t0
                eta = el / i * (len(rows) - i) / 60
                print(f"  {i}/{len(rows)}  已用 {el/60:.0f} 分钟  预计还需 {eta:.0f} 分钟", flush=True)
    fh.close()
    print(f"完成 → {out_csv}")
    summarize(args.mode, out_csv, args.tag)
    return 0


def summarize(mode: str, path: Path, tag: str = "") -> None:
    with path.open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    gt_pos = [r for r in rows if r["present_gt"] == "1" and r["sub_gt"]]
    negs = [r for r in rows if r["present_gt"] == "0"]
    per_sub: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in gt_pos:
        hit = r["sub_gt"] in (r["pred"] or "").split(",")
        per_sub[r["sub_gt"]][0] += 1
        per_sub[r["sub_gt"]][1] += 1 if hit else 0
    fp = sum(1 for r in negs if (r["pred"] or "").strip())
    errs = sum(1 for r in rows if r["error"])
    total_hit = sum(v[1] for v in per_sub.values())
    suffix = f"_{tag}" if tag else ""
    lines = [f"# 评测汇总（{mode}{suffix}）", "",
             f"- 样本 {len(rows)} 张：正样本 {len(gt_pos)}、负样本 {len(negs)}、失败 {errs}",
             (f"- 正样本命中 {total_hit}/{len(gt_pos)}"
              f"（{total_hit / max(len(gt_pos), 1) * 100:.1f}%）"),
             (f"- 负样本误报 {fp}/{len(negs)}"
              f"（{fp / max(len(negs), 1) * 100:.1f}%）"), "",
             "| 子项 | 样本 | 命中 | 召回 |", "|---|---|---|---|"]
    for sub in sorted(per_sub, key=lambda s: [int(x) for x in s.split(".")]):
        n, hit = per_sub[sub]
        lines.append(f"| {sub} | {n} | {hit} | {hit / n * 100:.0f}% |")
    md = path.with_name(f"summary_{mode}{suffix}.md")
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:7]))
    print(f"→ {md}")


if __name__ == "__main__":
    raise SystemExit(main())

