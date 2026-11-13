"""45 项检查项（试点）装载与提示词。

设计原则：
- `config/check_items.yaml` 是 45 项目录；`config/pilot_check_items.yaml` 决定本轮
  实际启用哪些项；`config/baseline_criteria.yaml` 提供子项判据。
- 一次模型调用只问一个子项，避免 45 项全塞一个 prompt 造成注意力稀释。
- 试点不注入点位上下文（离线评测显示点位上下文只增误报）。
- 图片可能来自公开文章并带人工红圈/水印，提示词明确要求“不要依赖标注”。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PROMPT_V1 = "pilot-v1"
PROMPT_V2 = "pilot-v2"


@dataclass(frozen=True)
class SubItemSpec:
    item_code: str
    item_name: str
    group: str
    sub_code: str
    sub_name: str
    criteria: str
    boundary: str
    observation: str
    detection_mode: str
    # 同一检查项下其它启用子项（"11.7 防爆格兰头脱落或未拧紧"），用于提示互斥
    siblings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class PilotCheckItems:
    version: str
    prompt_version: str
    specs: tuple[SubItemSpec, ...]
    max_calls_per_frame: int
    concurrency: int

    @property
    def enabled(self) -> bool:
        return bool(self.specs)

    def item_count(self) -> int:
        return len({s.item_code for s in self.specs})

    def to_dict(self) -> dict[str, Any]:
        items: dict[str, dict[str, Any]] = {}
        for spec in self.specs:
            item = items.setdefault(
                spec.item_code,
                {
                    "code": spec.item_code,
                    "name": spec.item_name,
                    "group": spec.group,
                    "detection_mode": spec.detection_mode,
                    "enabled": True,
                    "sub_items": [],
                },
            )
            item["sub_items"].append(
                {"code": spec.sub_code, "name": spec.sub_name}
            )
        return {
            "enabled": self.enabled,
            "version": self.version,
            "prompt_version": self.prompt_version,
            "max_calls_per_frame": self.max_calls_per_frame,
            "items": list(items.values()),
        }


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def load_pilot_check_items(config_dir: Path) -> PilotCheckItems | None:
    """装载试点配置；文件不存在或 enabled=false 时返回 None（保持旧链路）。"""
    pilot_path = config_dir / "pilot_check_items.yaml"
    if not pilot_path.exists():
        return None
    pilot = yaml.safe_load(pilot_path.read_text(encoding="utf-8")) or {}
    if not bool(pilot.get("enabled", False)):
        return None

    check_path = config_dir / "check_items.yaml"
    check = yaml.safe_load(check_path.read_text(encoding="utf-8")) or {}
    by_code = {item["code"]: item for item in check.get("items", [])}

    criteria_ref = Path(str(pilot.get("criteria_ref", "config/baseline_criteria.yaml")))
    criteria_path = config_dir / criteria_ref.name
    criteria_doc = yaml.safe_load(criteria_path.read_text(encoding="utf-8")) or {}
    criteria_by_sub = criteria_doc.get("sub_items", {})

    # 先按检查项分组，算出「同项其它启用子项」用于互斥提示
    enabled: dict[str, list[tuple[str, dict[str, Any], dict[str, Any]]]] = {}
    for item_cfg in pilot.get("items", []):
        item_code = str(item_cfg["code"])
        item = by_code.get(item_code)
        if item is None:
            raise ValueError(f"pilot_check_items: check_items.yaml 里没有 {item_code}")
        sub_by_code = {sub["code"]: sub for sub in item.get("sub_items", [])}
        for sub_code in item_cfg.get("sub_items", []):
            sub = sub_by_code.get(str(sub_code))
            if sub is None:
                raise ValueError(
                    f"pilot_check_items: {item_code} 没有子项 {sub_code}（check_items.yaml）"
                )
            crit = criteria_by_sub.get(str(sub_code))
            if crit is None:
                raise ValueError(
                    f"pilot_check_items: {sub_code} 没有判据（{criteria_path.name}）"
                )
            enabled.setdefault(item_code, []).append(
                (str(sub_code), sub, {"item": item, "crit": crit})
            )

    specs: list[SubItemSpec] = []
    for item_code, entries in enabled.items():
        item = entries[0][2]["item"]
        labels = {
            code: f"{code} {sub.get('name', code)}" for code, sub, _ in entries
        }
        for sub_code, sub, ctx in entries:
            crit = ctx["crit"]
            siblings = tuple(
                label for code, label in labels.items() if code != sub_code
            )
            specs.append(
                SubItemSpec(
                    item_code=item_code,
                    item_name=str(item.get("name", item_code)),
                    group=str(item.get("group", "")),
                    sub_code=sub_code,
                    sub_name=str(sub.get("name", sub_code)),
                    criteria=_text(crit.get("criteria")),
                    boundary=_text(crit.get("boundary")),
                    observation=_text(crit.get("observation")),
                    detection_mode=str(item.get("detection_mode", "vl_closeup")),
                    siblings=siblings,
                )
            )

    max_calls = int(pilot.get("max_calls_per_frame", len(specs) or 1))
    if len(specs) > max_calls:
        raise ValueError(
            f"pilot_check_items: 启用 {len(specs)} 个子项，超过 max_calls_per_frame={max_calls}"
        )
    concurrency = max(1, min(8, int(pilot.get("concurrency", 4))))

    return PilotCheckItems(
        version=str(pilot.get("version", "unknown")),
        prompt_version=str(pilot.get("prompt_version", "pilot-v1")),
        specs=tuple(specs),
        max_calls_per_frame=max_calls,
        concurrency=concurrency,
    )


def _clean_boundary(text: str) -> str:
    boundary = text
    for prefix in ("不算缺陷：", "不算缺陷:"):
        if boundary.startswith(prefix):
            boundary = boundary[len(prefix) :].strip()
    return boundary


OUTPUT_SPEC = (
    '{"present": false, "confidence": 0.0, "evidence": "", '
    '"bbox": null, "undecidable": false, "reason": ""}'
)


def _build_v1(spec: SubItemSpec, boundary: str) -> str:
    return f"""你是化工设备巡检视觉判定器。只判断一个检查项。

检查项：{spec.sub_code} {spec.sub_name}（{spec.item_code} {spec.item_name}）
判据：{spec.criteria}
边界（以下情况不算缺陷）：{boundary}
观察条件：{spec.observation}
上下文：无（图片可能带人工标注圈/水印；只根据可见缺陷判断，不要把标注当判据）

纪律：
- 看不清、被遮挡、画面中没有该设备 → present=false, undecidable=true
- confidence 取 0~1 的真实把握，禁止照抄示例
- bbox 用 0~1000 相对坐标；无法给出写 null
- 只输出严格 JSON，不要 markdown

输出：
{OUTPUT_SPEC}
"""


def _build_v2(spec: SubItemSpec, boundary: str) -> str:
    siblings = ""
    if spec.siblings:
        lines = "\n".join(f"- {label}" for label in spec.siblings)
        siblings = (
            "【互斥项：画面更符合下列相邻子项时，本题一律判 present=false】\n"
            f"{lines}\n\n"
        )

    return f"""你是化工设备巡检视觉判定器。只判断一个检查项，输出严格 JSON。

【要判的项】
{spec.sub_code} {spec.sub_name}（{spec.item_code} {spec.item_name}）

【判据：必须命中其中一条，才能给 present=true】
{spec.criteria}

【否定清单：出现以下任一情况，一律 present=false】
{boundary}

{siblings}【观察条件】
{spec.observation}

【看图纪律】
1. 先按否定清单排除，再判是否命中判据；"看起来可疑"不是命中理由。
2. 图片可能带人工红圈、箭头或水印：这些是标注，不是判据。只描述你看到的实体缺陷，
   不要写"红圈内""箭头指向"之类的话。
3. evidence 必须同时写清三件事：部位（画面哪个位置）+ 现象（看到的具体物理状态）+
   判据命中点（对应上面判据的哪一句）。少于 15 个字按无效处理。
4. 看不清、被遮挡、画幅内没有该设备 → present=false 且 undecidable=true，
   并在 reason 写清原因。
5. confidence 是真实把握（0~1）：拿不准就给 0.4~0.6，不要照抄示例值。
6. bbox 用 0~1000 相对坐标框住缺陷本体；给不出就写 null。

输出（只输出这一行 JSON，不要 markdown、不要解释）：
{OUTPUT_SPEC}
"""


def build_sub_item_prompt(
    spec: SubItemSpec,
    point: dict[str, Any] | None = None,
    *,
    version: str = PROMPT_V1,
) -> str:
    """单个子项提示词。

    ``version`` 选 ``pilot-v1``（现状）或 ``pilot-v2``（否定清单前置 + 互斥 + 标注警告 +
    证据三段式）。point 暂不注入，保留参数便于后续按点位筛选。
    """
    del point  # 试点阶段明确不注入点位上下文
    boundary = _clean_boundary(spec.boundary)
    if version == PROMPT_V2:
        return _build_v2(spec, boundary)
    return _build_v1(spec, boundary)


__all__ = [
    "PROMPT_V1",
    "PROMPT_V2",
    "PilotCheckItems",
    "SubItemSpec",
    "build_sub_item_prompt",
    "load_pilot_check_items",
]
