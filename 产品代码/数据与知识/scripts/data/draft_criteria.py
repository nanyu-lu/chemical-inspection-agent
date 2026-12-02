"""按现有素材自动起草判据（不调模型），产出一份可复核的草稿。

输入：
    data/eval/coverage.csv            每个子项的样本量
    data/datasets/local/45项/*/labels.csv  业主训练文档正文（note 列）
    产品代码/数据与知识/config/sub_items_catalog.yaml     子项名称与所属大类

产出：
    产品代码/数据与知识/config/baseline_criteria.draft.yaml   判据草稿（enabled=false, criteria_confirmed=false）
    项目文档/03-评测与数据/判据草稿-复核表.csv  逐条可读版，供专家确认

规则：草稿里的「可判证据」全部取自业主文档同一子项的原文描述，不臆造；
没有原文的子项只写名称 + 通用纪律，并标 needs_text=true 提示需要人工补。
"""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path("/Users/nanyu/Documents/AI/AI项目/化工巡检")
DATA = ROOT / "本地私有" / "运行数据" / "data" / "datasets" / "local" / "45项"
CATALOG = ROOT / "产品代码/数据与知识/config/sub_items_catalog.yaml"
COVERAGE = ROOT / "本地私有" / "运行数据" / "data" / "eval" / "coverage.csv"
OUT_YAML = ROOT / "产品代码/数据与知识/config" / "baseline_criteria.draft.yaml"
OUT_CSV = ROOT / "项目文档" / "03-评测与数据" / "判据草稿-复核表.csv"
MIN_IMAGES = 5

NEAR_KEYWORDS = ("丝扣", "铭牌", "表盘", "标识", "标志", "标线", "接线", "线号", "读表")
MID_KEYWORDS = ("人员", "作业", "通道", "区", "平台", "脚手架")


def clean(text: str) -> str:
    return " ".join(str(text or "").split()).strip(" 。；;")


def bigrams(text: str) -> set[str]:
    text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def pick_evidence(notes: list[str], target: str) -> tuple[list[str], float]:
    """只留与子项名称相关的原文：bigram 重合度 < 0.15 的一律不要。

    否则会把「砂轮机无防护罩」这种串到「爆破片夹持器」名下 —— 标签本身就是猜的。
    """
    target_grams = bigrams(target)
    scored = []
    for note in set(notes):
        grams = bigrams(note)
        if not grams or not target_grams:
            continue
        inter = len(grams & target_grams)
        score = inter / min(len(grams), len(target_grams)) if inter else 0.0
        if score >= 0.15:
            scored.append((score, note))
    scored.sort(reverse=True)
    return [n for _s, n in scored[:3]], (scored[0][0] if scored else 0.0)


def observation_for(name: str) -> str:
    if any(k in name for k in NEAR_KEYWORDS):
        return "近景，目标部位占画面 1/3 以上且可分辨单颗/单处细节"
    if any(k in name for k in MID_KEYWORDS):
        return "中景，目标主体与作业环境同时入画"
    return "中近景，能看清设备本体与异常部位"


def main() -> int:
    catalog = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    sub_meta: dict[str, tuple[str, str, str]] = {}
    for item in catalog["items"]:
        for sub in item["sub_items"]:
            sub_meta[str(sub["code"])] = (str(item["code"]), str(item["name"]),
                                          str(sub["name"]))

    counts = {}
    with COVERAGE.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if r["够训练(≥5)"] == "是":
                counts[r["sub_code"]] = int(r["唯一图数"])

    texts: dict[str, list[str]] = defaultdict(list)
    batches: dict[str, set[str]] = defaultdict(set)
    for batch_dir in sorted(p for p in DATA.iterdir() if p.is_dir()):
        labels = batch_dir / "labels.csv"
        if not labels.exists():
            continue
        with labels.open(encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                sub = r.get("sub_code") or ""
                status = (r.get("label_status") or "").strip()
                # 只用「较可信 / 无状态（第三批按序号）」的原文，避免把猜错的标签
                # 当成判据证据（待确认的映射本身可能是错的）
                trusted = status in {"较可信", "labeled", ""}
                note = clean(r.get("note") or r.get("content") or "")
                if trusted and sub in counts and note and len(note) >= 6:
                    texts[sub].append(note)
                    batches[sub].add(batch_dir.name[:3])

    draft: dict[str, dict] = {}
    review: list[dict] = []
    for sub in sorted(counts, key=lambda s: [int(x) for x in s.split(".")]):
        item_code, item_name, sub_name = sub_meta.get(sub, ("", "", sub))
        samples, match = pick_evidence(texts.get(sub, []), sub_name + item_name)
        if samples:
            evidence = "；".join(s[:60] for s in samples)
            criteria = (f"{item_name}/{sub_name}。画面中可见的缺陷证据（取自业主文档同子项描述）："
                        f"{evidence}。")
            needs_text = False
        else:
            criteria = f"{item_name}/{sub_name}：画面中出现该子项描述的可见状态，且能指出具体部位。"
            needs_text = True
        draft[sub] = {
            "name": sub_name,
            "item_code": item_code,
            "criteria": criteria,
            "boundary": ("不算缺陷：画面中没有该设备/部位；目标被完全遮挡或小于可辨识尺寸；"
                         "仅有红圈、白字说明、水印等标注而无实体异常。"),
            "observation": observation_for(sub_name),
            "draft": True,
            "criteria_confirmed": False,
            "enabled": False,
            "needs_text": needs_text,
        }
        review.append({
            "sub_code": sub, "item": f"{item_code} {item_name}", "name": sub_name,
            "样本数": counts[sub], "证据匹配度": round(match, 2), "来源批次": "、".join(sorted(batches.get(sub, []))) or "目录名",
            "criteria": criteria, "observation": draft[sub]["observation"],
            "需人工补正文": "是" if needs_text else "否", "确认(是/否)": "", "修正意见": "",
        })

    doc = {
        "version": "2026-11-20.draft.1",
        "note": "自动起草，未经专家确认；enabled 全为 false，确认后再逐批启用",
        "source": "业主训练文档正文（第四~七批 labels.csv 的 note 列）+ 目录名",
        "sub_items": draft,
    }
    OUT_YAML.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False),
                        encoding="utf-8")
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(review[0]))
        w.writeheader()
        w.writerows(review)

    no_text = sum(1 for r in review if r["需人工补正文"] == "是")
    print(f"起草 {len(draft)} 条（其中 {no_text} 条缺原文、只用名称）")
    print(f"→ {OUT_YAML}\n→ {OUT_CSV}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
