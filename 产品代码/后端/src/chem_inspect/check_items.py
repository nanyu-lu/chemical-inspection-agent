"""45 项检查项（试点）装载与提示词。

设计原则：
- `产品代码/数据与知识/config/check_items.yaml` 是 45 项目录；`产品代码/数据与知识/config/pilot_check_items.yaml` 决定本轮
  实际启用哪些项；`产品代码/数据与知识/config/baseline_criteria.yaml` 提供子项判据。
- 一次模型调用只问一个子项，避免 45 项全塞一个 prompt 造成注意力稀释。
- 试点不注入点位上下文（离线评测显示点位上下文只增误报）。
- 图片可能来自公开文章并带人工红圈/水印，提示词明确要求“不要依赖标注”。
"""

from __future__ import annotations

import os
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
    # 先花 1 次调用判断"画面里有没有这类设备"，没有就跳过该大类所有子项
    prescreen: bool = True
    # 同一处缺陷被多个子项同时判为隐患时的 bbox 重合阈值（0~1）
    dedupe_iou: float = 0.5
    # 包含度阈值：小框有多少比例落在对方框内（解决「大框套小框」IoU 偏低漏合并）
    dedupe_contain: float = 0.7
    # 预筛用的大类锚点：(item_code, 可见主体描述)
    prescreen_anchors: tuple[tuple[str, str], ...] = field(default_factory=tuple)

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

    criteria_ref = Path(str(pilot.get("criteria_ref", "产品代码/数据与知识/config/baseline_criteria.yaml")))
    criteria_path = config_dir / criteria_ref.name
    criteria_doc = yaml.safe_load(criteria_path.read_text(encoding="utf-8")) or {}
    criteria_by_sub = criteria_doc.get("sub_items", {})

    # 先按检查项分组，算出「同项其它启用子项」用于互斥提示
    enabled: dict[str, list[tuple[str, dict[str, Any], dict[str, Any]]]] = {}
    # 子项名以 sub_items_catalog.yaml（586 条全量目录）为准；check_items.yaml 只是旧 4 类清单，
    # 里面没有的子项不再报错，而是回退到目录里的名称。
    catalog_path = config_dir / "sub_items_catalog.yaml"
    catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
    catalog_names: dict[str, str] = {}
    catalog_item_names: dict[str, str] = {}
    for cat_item in catalog.get("items", []):
        code = str(cat_item.get("code"))
        catalog_item_names[code] = str(cat_item.get("name", code))
        for cat_sub in cat_item.get("sub_items", []):
            catalog_names[str(cat_sub.get("code"))] = str(cat_sub.get("name", ""))
    for item_cfg in pilot.get("items", []):
        item_code = str(item_cfg["code"])
        item = by_code.get(item_code)
        if item is None:
            if item_code not in catalog_item_names:
                raise ValueError(f"pilot_check_items: 目录里没有 {item_code}")
            item = {"code": item_code, "name": catalog_item_names[item_code],
                    "sub_items": []}
        sub_by_code = {sub["code"]: sub for sub in item.get("sub_items", [])}
        for sub_code in item_cfg.get("sub_items", []):
            sub = sub_by_code.get(str(sub_code))
            if sub is None:
                name = catalog_names.get(str(sub_code))
                if not name:
                    raise ValueError(
                        f"pilot_check_items: {item_code} 没有子项 {sub_code}"
                        "（check_items.yaml 与 sub_items_catalog.yaml 都查不到）"
                    )
                sub = {"code": str(sub_code), "name": name}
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

    limit = int(os.environ.get("CHECK_ITEMS_MAX_SUBS", "0") or 0)
    if limit > 0 and len(specs) > limit:
        specs = specs[:limit]

    max_calls = int(pilot.get("max_calls_per_frame", len(specs) or 1))
    if len(specs) > max_calls:
        raise ValueError(
            f"pilot_check_items: 启用 {len(specs)} 个子项，超过 max_calls_per_frame={max_calls}"
        )
    concurrency = max(1, min(8, int(pilot.get("concurrency", 4))))

    anchors: list[tuple[str, str]] = []
    for item_code, entries in enabled.items():
        item = entries[0][2]["item"]
        cfg = next(
            (c for c in pilot.get("items", []) if str(c.get("code")) == item_code), {}
        )
        anchor = _text(cfg.get("anchor")) or _text(item.get("name")) or item_code
        anchors.append((item_code, anchor))

    return PilotCheckItems(
        version=str(pilot.get("version", "unknown")),
        prompt_version=str(pilot.get("prompt_version", "pilot-v1")),
        specs=tuple(specs),
        max_calls_per_frame=max_calls,
        concurrency=concurrency,
        prescreen=bool(pilot.get("prescreen", True)),
        dedupe_iou=float(pilot.get("dedupe_iou", 0.5)),
        dedupe_contain=float(pilot.get("dedupe_contain", 0.7)),
        prescreen_anchors=tuple(anchors),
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
2. 图片可能带人工红圈、箭头、水印或白底红字说明：这些都是标注，不是判据。
   只描述你看到的实体缺陷，不要写"红圈内""箭头指向"之类的话；
   图上写着的缺陷名称也不能当证据（可能是别人标的，也可能标错）。
3. evidence 必须同时写清三件事：部位（画面哪个位置）+ 现象（看到的具体物理状态）+
   判据命中点（对应上面判据的哪一句）。少于 15 个字按无效处理。
4. 看不清、被遮挡、画幅内没有该设备 → present=false 且 undecidable=true，
   并在 reason 写清原因。
5. confidence 是真实把握（0~1）：拿不准就给 0.4~0.6，不要照抄示例值。
6. bbox 用 0~1000 相对坐标框住缺陷本体；给不出就写 null。

输出（只输出这一行 JSON，不要 markdown、不要解释）：
{OUTPUT_SPEC}
"""


PRESCREEN_OUTPUT_SPEC = (
    '{"items": [{"code": "CI-06", "present": false, "reason": ""}], '
    '"other_present": false, "other_desc": ""}'
)


def build_prescreen_prompt(anchors: tuple[tuple[str, str], ...]) -> str:
    """预筛提示词：先回答画面里到底有没有这类设备。

    与子项提示词的区别（也是它的价值）：
    - 不预设缺陷，只回答"这类设备在不在画面里"；
    - 一次覆盖全部启用大类，成本 1 次调用；
    - 返回 present=false 的大类，其子项不再调用，从源头避免"对着管道硬找法兰螺栓"
      和"把法兰缺陷记到防爆电气名下"。
    """
    lines = "\n".join(f"- {code}：{anchor}" for code, anchor in anchors)
    return f"""你是化工巡检图像预筛器。只判断画面里出现了哪些设备大类，不判断缺陷。

候选大类（code：可见主体）：
{lines}

判断规则：
1. 必须能在画面里指出该设备本体或其特征部位（如法兰圆盘与周向螺栓、防爆接线盒与格兰头）。
2. 只拍到管道、支架、地面、墙面、人员等背景 → 该类 present=false。
3. 设备被完全遮挡或小到无法辨认 → present=false。
4. 图片可能带人工红圈、箭头、水印：这些是标注，不是设备，也不能作为 present=true 的依据。
5. 每类都要给出结论，不要遗漏；reason 用一句话写依据（画面哪个位置看到了什么）。
6. 清单外：如果画面里存在明显的设备类隐患，但设备不属于上面任何一类
   （如电缆桥架、消防沙池、气瓶、叉车、配电箱、吨桶等），
   令 other_present=true，并在 other_desc 用一句话写「设备 + 看到什么异常 + 位置」，
   例如「电缆桥架盖板缺失，左上角电缆裸露」。没有就给 false 与空串。
7. other 只写你确实看到的实体，不要猜清单里最接近的那一类。

只输出严格 JSON，不要 markdown、不要解释：
{PRESCREEN_OUTPUT_SPEC}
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
    "PRESCREEN_OUTPUT_SPEC",
    "PROMPT_V1",
    "PROMPT_V2",
    "PilotCheckItems",
    "SubItemSpec",
    "build_prescreen_prompt",
    "build_sub_item_prompt",
    "load_pilot_check_items",
]
