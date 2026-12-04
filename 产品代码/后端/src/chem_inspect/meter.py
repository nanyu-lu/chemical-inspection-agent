"""表计读数（OCR，14 项之 ⑤）。

分工：
- 模型只负责**把数字读出来**（读数、单位、把握）；
- 超限判定由这里用**量程表**（目录小项配置）比对完成；
- **没有量程就只给读数 + 强制人工**，绝不猜"正常"。

之所以单独成模块：HZ-03「表计读数异常」在 taxonomy 里 judged_by=ocr，
视觉类别判定（vl_categories）不包含它，所以此前这条能力是空白。
"""

from __future__ import annotations

import json
from math import isfinite
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .contracts import MeterReading
from .imaging import DEFAULT_LONG_SIDE, load_image, resize_long_side, to_jpeg

OCR_PROMPT_VERSION = "ocr-v1"
OCR_LONG_SIDE = 1600  # 表盘数字小，默认给更高分辨率

METER_PROMPT = """读取图中仪表的**当前示值**：指针尖端指向的刻度值，或数显屏显示的数字。
只输出严格 JSON，不要 markdown、不要解释：
{"raw_text": "示值文本", "value": 数值或 null, "unit": "单位或 null", "confidence": 0.95}

规则：
- 模拟指针表：value 必须是指针**尖端所指**的刻度值。表盘四周印刷的刻度数字
  （例如 -0.1 / 0 / 0.1 / 0.5 这类均匀分布的数字）是刻度，**不是**读数，禁止拿它们当 value。
  指针压在两个刻度之间时，按比例估读到最小刻度的一位，并在 confidence 上体现把握。
- 数显表：value 取屏幕上显示的数字。
- value 必须能解析为十进制数（如 12.3、0、-5.2）；实在看不清就给 null。
- 单位只放 unit（MPa、℃、m³/h…），不要混进 value。
- confidence 取 0~1：指针模糊、玻璃反光、数字残缺时应低于 0.5。
- 不要推算、不要按常见值补全，只报你真正看到的示值。
"""


@dataclass(frozen=True)
class MeterRange:
    """量程与正常区间，单位与读数一致。"""

    unit: str = ""
    min_value: float | None = None
    max_value: float | None = None
    normal_min: float | None = None
    normal_max: float | None = None
    meter_id: str | None = None
    normal_fraction: tuple[float, float] | None = None

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> MeterRange:
        def _f(key: str) -> float | None:
            value = raw.get(key)
            return None if value is None else float(value)

        fraction = raw.get("normal_fraction")
        if fraction is not None:
            low, high = map(float, fraction)
            if not 0 <= low < high <= 1:
                raise ValueError("读表正常区间比例无效")
            fraction = (low, high)
        return cls(
            normal_fraction=fraction,
            unit=str(raw.get("unit", "")),
            min_value=_f("min"),
            max_value=_f("max"),
            normal_min=_f("normal_min"),
            normal_max=_f("normal_max"),
            meter_id=raw.get("meter_id"),
        )

    def has_bounds(self) -> bool:
        return any(
            v is not None
            for v in (
                self.normal_min,
                self.normal_max,
                self.min_value,
                self.max_value,
            )
        )


@dataclass(frozen=True)
class MeterConfig:
    enabled: bool = True
    ocr_model: str = "qwen-vl-ocr"
    long_side: int = OCR_LONG_SIDE
    min_confidence: float = 0.60
    entries: dict[str, MeterRange] = field(default_factory=dict)

    def lookup(
        self, point_id: str | None, meter_id: str | None = None
    ) -> MeterRange | None:
        if not self.enabled:
            return None
        keys = []
        if point_id and meter_id:
            keys.append(f"{point_id}|{meter_id}")
        if point_id:
            keys.append(point_id)
        if meter_id:
            keys.append(meter_id)
        for key in keys:
            rng = self.entries.get(key)
            if rng is not None:
                return rng
        return None

    @classmethod
    def from_yaml(cls, path: Path) -> MeterConfig:
        if not path.exists():
            return cls(enabled=False)
        doc: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entries = {
            str(key): MeterRange.parse(value or {})
            for key, value in (doc.get("entries") or {}).items()
        }
        return cls(
            enabled=bool(doc.get("enabled", True)),
            ocr_model=str(doc.get("ocr_model", "qwen-vl-ocr")),
            long_side=int(doc.get("long_side", OCR_LONG_SIDE)),
            min_confidence=float(doc.get("min_confidence", 0.60)),
            entries=entries,
        )


@dataclass(frozen=True)
class MeterDecision:
    is_hazard: bool
    reason: str
    need_review: bool = True
    out_of_range: bool = False
    unknown_range: bool = False
    level: str | None = None


def parse_meter_output(text: str) -> MeterReading:
    """解析 OCR 输出。允许 markdown 围栏；多余字段忽略（模型常多吐 scale/angle）。"""
    raw = text.strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError("OCR 输出不是 JSON 对象")

    def number(key: str) -> float | None:
        try:
            value = float(str(data.get(key)).strip())
            return value if isfinite(value) else None
        except (TypeError, ValueError):
            return None

    try:
        confidence = float(data.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0

    unit = data.get("unit")
    payload = {
        "meter_id": data.get("meter_id"),
        "raw_text": str(data.get("raw_text") or ""),
        "value": number("value"),
        "scale_min": number("scale_min"),
        "scale_max": number("scale_max"),
        "unit": None if unit in (None, "") else str(unit),
        "confidence": max(0.0, min(1.0, confidence)),
    }
    try:
        return MeterReading.model_validate(payload)
    except ValidationError:  # 兜底：宁可给低置信度读数，也不要整条丢弃
        return MeterReading(raw_text=payload["raw_text"], confidence=0.0)


def meter_prompt(read_scale: bool) -> str:
    if not read_scale:
        return METER_PROMPT
    return METER_PROMPT + (
        "\n同时返回 scale_min 和 scale_max，即同一个表盘、同一个单位的可见刻度下限和上限。"
        "不能清晰看出任一端点时，该端点返回 null。"
    )


def read_meter(
    image_bytes: bytes,
    *,
    client: Any,
    model: str,
    long_side: int = DEFAULT_LONG_SIDE,
    read_scale: bool = False,
) -> tuple[MeterReading, Any]:
    """调 OCR 模型读数。返回 (读数, 原始 LLMResult)。"""
    img = load_image(image_bytes)
    work = resize_long_side(img, long_side)
    payload = to_jpeg(work)
    res = client.chat_vision(payload, meter_prompt(read_scale), model=model, json_mode=True)
    return parse_meter_output(res.text), res


def evaluate(
    reading: MeterReading, rng: MeterRange | None, *, min_confidence: float = 0.60
) -> MeterDecision:
    """用规则表判定读数是否异常。没有量程 → 不判异常，转人工。"""
    unit = rng.unit if rng and rng.unit else (reading.unit or "")

    if reading.value is None:
        return MeterDecision(
            is_hazard=False,
            reason="未能读出有效数值，需人工抄录表盘",
            need_review=True,
            unknown_range=rng is None or not rng.has_bounds(),
        )

    # 读得出数字但没把握（反光/模糊/指针压线）→ 不能算「正常」，转人工复核
    if reading.confidence < min_confidence:
        return MeterDecision(
            is_hazard=False,
            reason=(
                f"读数 {reading.value:g}{unit} 但把握不足"
                f"（{reading.confidence:.2f} < {min_confidence}），请人工核对"
            ),
            need_review=True,
        )

    if rng and rng.unit and reading.unit != rng.unit:
        return MeterDecision(is_hazard=False, reason="读数单位与配置无法核对，待人工确认")

    if rng and rng.normal_fraction is not None:
        low, high = reading.scale_min, reading.scale_max
        if low is None or high is None or not low < high or not low <= reading.value <= high:
            return MeterDecision(is_hazard=False, reason="无法可靠核对表盘刻度范围，待读表核实")
        start, end = rng.normal_fraction
        fraction = (reading.value - low) / (high - low)
        outside = not start <= fraction <= end
        status = "超出" if outside else "处于"
        return MeterDecision(
            is_hazard=outside, out_of_range=outside, need_review=outside,
            reason=f"读数 {reading.value:g}{unit}，{status}小项要求的表盘刻度区间",
        )

    if rng is None or not rng.has_bounds():
        return MeterDecision(
            is_hazard=False,
            reason=f"读数 {reading.value:g}{unit}；缺量程/报警值，无法判定超限，请人工确认",
            need_review=True,
            unknown_range=True,
        )

    low = rng.normal_min if rng.normal_min is not None else rng.min_value
    high = rng.normal_max if rng.normal_max is not None else rng.max_value

    if high is not None and reading.value > high:
        return MeterDecision(
            is_hazard=True,
            out_of_range=True,
            reason=f"读数 {reading.value:g}{unit} 高于上限 {high:g}{unit}",
        )
    if low is not None and reading.value < low:
        return MeterDecision(
            is_hazard=True,
            out_of_range=True,
            reason=f"读数 {reading.value:g}{unit} 低于下限 {low:g}{unit}",
        )
    if rng.max_value is not None and reading.value > rng.max_value:
        return MeterDecision(
            is_hazard=True,
            out_of_range=True,
            reason=f"读数 {reading.value:g}{unit} 超出量程上限 {rng.max_value:g}{unit}",
        )
    if rng.min_value is not None and reading.value < rng.min_value:
        return MeterDecision(
            is_hazard=True,
            out_of_range=True,
            reason=f"读数 {reading.value:g}{unit} 低于量程下限 {rng.min_value:g}{unit}",
        )

    return MeterDecision(
        is_hazard=False,
        reason=f"读数 {reading.value:g}{unit}，在正常区间内",
        need_review=False,
    )


__all__ = [
    "METER_PROMPT",
    "OCR_PROMPT_VERSION",
    "MeterConfig",
    "MeterDecision",
    "MeterRange",
    "evaluate",
    "parse_meter_output",
    "read_meter",
]
