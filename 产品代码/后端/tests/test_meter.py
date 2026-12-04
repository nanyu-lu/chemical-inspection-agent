"""OCR 读表（HZ-03）：解析、量程判定、流水线接线（不调用真实模型）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from chem_inspect.contracts import FrameRef, MeterReading
from chem_inspect.meter import (
    MeterConfig,
    MeterRange,
    evaluate,
    parse_meter_output,
)
from chem_inspect.prompt import load_taxonomy
from chem_inspect.rules import RuleSet

RULES = RuleSet.from_yaml(Path("产品代码/数据与知识/config/hazard_rules.yaml"))
TAXONOMY = load_taxonomy(Path("产品代码/数据与知识/config/hazard_taxonomy.yaml"))

METER_JSON = json.dumps(
    {"raw_text": "1.8 MPa", "value": 1.8, "unit": "MPa", "confidence": 0.92},
    ensure_ascii=False,
)
VISION_JSON = json.dumps(
    {"detections": [], "other_observations": "未见明显隐患"}, ensure_ascii=False
)


def test_parse_plain_and_fenced() -> None:
    reading = parse_meter_output(METER_JSON)
    assert reading.value == pytest.approx(1.8)
    assert reading.unit == "MPa"
    assert reading.confidence == pytest.approx(0.92)

    fenced = parse_meter_output("```json\n" + METER_JSON + "\n```")
    assert fenced.value == pytest.approx(1.8)


def test_parse_tolerates_extra_fields_and_bad_value() -> None:
    reading = parse_meter_output(
        '{"raw_text":"约 2 格","value":"约2","unit":"","confidence":1.7,"scale":1.6}'
    )
    assert reading.value is None  # 不可解析 → None，不瞎猜
    assert reading.unit is None
    assert reading.confidence == pytest.approx(1.0)  # 夹到 0~1


def test_parse_rejects_non_object() -> None:
    with pytest.raises(TypeError):
        parse_meter_output("[1, 2, 3]")


def test_evaluate_without_range_never_says_normal() -> None:
    decision = evaluate(MeterReading(raw_text="1.8", value=1.8, unit="MPa", confidence=0.92), None)
    assert decision.is_hazard is False
    assert decision.unknown_range is True
    assert decision.need_review is True
    assert "缺量程" in decision.reason


def test_evaluate_flags_out_of_range() -> None:
    rng = MeterRange(unit="MPa", normal_min=0.3, normal_max=1.2)
    decision = evaluate(MeterReading(raw_text="1.8", value=1.8, unit="MPa", confidence=0.92), rng)
    assert decision.is_hazard is True
    assert decision.out_of_range is True
    assert "高于上限" in decision.reason


def test_evaluate_inside_range_is_normal() -> None:
    rng = MeterRange(unit="MPa", normal_min=0.3, normal_max=1.2)
    decision = evaluate(MeterReading(raw_text="0.8", value=0.8, unit="MPa", confidence=0.92), rng)
    assert decision.is_hazard is False
    assert decision.need_review is False


def test_evaluate_unreadable_value_needs_human() -> None:
    decision = evaluate(MeterReading(raw_text="模糊"), None)
    assert decision.is_hazard is False
    assert decision.need_review is True
    assert "未能读出" in decision.reason


def test_low_confidence_reading_needs_human() -> None:
    """读得出数字但把握不足 → 不能判正常，转人工核对。"""
    rng = MeterRange(unit="MPa", normal_min=0.3, normal_max=1.2)
    reading = MeterReading(raw_text="0.8", value=0.8, unit="MPa", confidence=0.3)
    decision = evaluate(reading, rng)
    assert decision.is_hazard is False
    assert decision.need_review is True
    assert "把握不足" in decision.reason


def test_config_lookup_and_disable() -> None:
    cfg = MeterConfig(
        entries={
            "WH-A-03|P-101": MeterRange(unit="MPa", normal_max=1.2),
            "WH-A-04": MeterRange(unit="MPa", normal_max=2.0),
        }
    )
    assert cfg.lookup("WH-A-03", "P-101") == MeterRange(unit="MPa", normal_max=1.2)
    assert cfg.lookup("WH-A-04") == MeterRange(unit="MPa", normal_max=2.0)
    assert cfg.lookup("WH-A-03") is None
    assert MeterConfig(enabled=False, entries=cfg.entries).lookup("WH-A-04") is None


class MixedClient:
    """按 prompt 分辨「读表」与「视觉判定」。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def chat_vision(self, image: bytes, prompt: str, **kwargs: object) -> object:
        self.prompts.append(prompt)
        text = METER_JSON if "读取图中仪表" in prompt else VISION_JSON
        return type(
            "R",
            (),
            {
                "text": text,
                "model": "fake",
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "latency_ms": 1,
            },
        )()


def _jpeg() -> bytes:
    buf = BytesIO()
    Image.effect_noise((800, 600), 60).convert("RGB").save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def _ref(point_id: str = "WH-A-03") -> FrameRef:
    return FrameRef(
        task_id="T-1",
        point_id=point_id,
        captured_at=datetime.now(UTC),
        frame_uri="local://raw/T-1/a.jpg",
    )
