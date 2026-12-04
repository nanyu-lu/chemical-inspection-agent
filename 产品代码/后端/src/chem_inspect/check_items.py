"""Checklist item definitions and model prompts."""
from __future__ import annotations

from dataclasses import dataclass, field

from .meter import MeterRange


PROMPT_V1 = "check-v1"
PROMPT_V2 = "check-v2"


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
    meter_range: MeterRange | None = None
    crop_verify: bool = True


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
    *,
    version: str = PROMPT_V1,
) -> str:
    """Build a prompt for one numbered checklist item."""
    boundary = _clean_boundary(spec.boundary)
    if version == PROMPT_V2:
        return _build_v2(spec, boundary)
    return _build_v1(spec, boundary)


__all__ = [
    "PRESCREEN_OUTPUT_SPEC",
    "PROMPT_V1",
    "PROMPT_V2",
    "SubItemSpec",
    "build_prescreen_prompt",
    "build_sub_item_prompt",
]
