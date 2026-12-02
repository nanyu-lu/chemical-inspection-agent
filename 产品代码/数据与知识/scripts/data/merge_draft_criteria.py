"""把自动起草的判据合并进正式判据文件（不覆盖已有条目、不自动启用）。

规则：
- 已存在的 sub_code（专家确认过的 9 条）原样保留，草稿不覆盖；
- 新增条目带 draft: true / criteria_confirmed: false，仍需人工确认；
- 只改 产品代码/数据与知识/config/baseline_criteria.yaml，不动 pilot_check_items.yaml（不影响线上判定）。
"""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

ROOT = Path("/Users/nanyu/Documents/AI/AI项目/化工巡检")
TARGET = ROOT / "产品代码/数据与知识/config/baseline_criteria.yaml"
DRAFT = ROOT / "产品代码/数据与知识/config/baseline_criteria.draft.yaml"

HEADER = """# 45 项 · 视觉判据
#
# 两段来源：
#   ① 专家逐条写过的子项（criteria_confirmed: true）—— 线上判定用这些；
#   ② 2026-11-20 由业主训练文档自动起草（draft: true, criteria_confirmed: false）——
#      只作为骨架，boundary 是统一模板，启用前必须人工细化并确认。
#   ③ 未在此文件的子项，无法进入 pilot_check_items（loader 会直接报错）。
#
# 判据只描述「看得见的视觉证据」，不引用现场台账，不放答案特征。

"""


def main() -> int:
    target = yaml.safe_load(TARGET.read_text(encoding="utf-8")) or {}
    draft = yaml.safe_load(DRAFT.read_text(encoding="utf-8")) or {}
    existing: dict = target.get("sub_items") or {}
    incoming: dict = draft.get("sub_items") or {}

    added, skipped = [], []
    for sub, body in incoming.items():
        if sub in existing:
            skipped.append(sub)
            continue
        clean = {k: v for k, v in body.items()
                 if k in {"name", "criteria", "boundary", "observation"}}
        clean["draft"] = True
        clean["criteria_confirmed"] = False
        existing[sub] = clean
        added.append(sub)

    def order(key: str) -> list[int]:
        return [int(x) for x in key.split(".")]

    merged = {k: existing[k] for k in sorted(existing, key=order)}
    doc = {
        "version": "2026-11-20.merged.1",
        "sub_items": merged,
    }
    shutil.copy2(TARGET, TARGET.with_suffix(".yaml.bak"))
    TARGET.write_text(
        HEADER + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )
    print(f"合并完成：新增 {len(added)} 条，跳过已存在 {len(skipped)} 条"
          f"（{', '.join(sorted(skipped, key=order))}）")
    print(f"判据总数 {len(merged)} 条 → {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
