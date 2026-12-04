"""45 项试点：装载、提示词、单子项裁决、一帧多事件。"""

from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from chem_inspect.check_items import build_sub_item_prompt
from chem_inspect.catalog import catalog_specs
from chem_inspect.contracts import FrameRef, SubItemVerdict
from chem_inspect.pipeline import (
    parse_sub_item_output,
)
from chem_inspect.prompt import load_taxonomy
from chem_inspect.rules import RuleSet, decide_sub_item

RULES = RuleSet.from_yaml(Path("产品代码/数据与知识/config/hazard_rules.yaml"))
TAXONOMY = load_taxonomy(Path("产品代码/数据与知识/config/hazard_taxonomy.yaml"))
SPECS = tuple(spec for spec in catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml"))
              if spec.sub_code == "6.11")


def _image_bytes() -> bytes:
    img = Image.new("RGB", (240, 180), (180, 180, 180))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _ref() -> FrameRef:
    return FrameRef(
        task_id="T-1",
        point_id="WH-A-03",
        captured_at=datetime.now(UTC),
        frame_uri="local://raw/T-1/a.jpg",
    )




def test_prompt_contains_criteria_and_no_site_claim() -> None:
    spec = SPECS[0]
    prompt = build_sub_item_prompt(spec)
    assert spec.criteria in prompt
    assert "不要把标注当判据" in prompt
    assert "现场巡检实拍图" not in prompt


def _decision(output: SubItemVerdict):
    spec = SPECS[0]
    return decide_sub_item(
        RULES,
        output,
        item_code=spec.item_code,
        item_name=spec.item_name,
        sub_code=spec.sub_code,
        sub_name=spec.sub_name,
        detection_mode=spec.detection_mode,
    )


def test_decide_positive() -> None:
    decision = _decision(
        SubItemVerdict(present=True, confidence=0.92, evidence="螺栓孔空置", bbox=[1, 2, 3, 4])
    )
    assert decision.is_hazard is True
    assert decision.hazard_type == "CI-06/6.11"
    assert decision.check_item_code == "CI-06"
    assert decision.sub_item_code == "6.11"
    assert decision.need_manual_review is True
    assert "判据条款待专家确认" in decision.reason


def test_decide_undecidable() -> None:
    decision = _decision(
        SubItemVerdict(present=False, confidence=0.2, undecidable=True, reason="图像模糊")
    )
    assert decision.is_hazard is False
    assert decision.need_manual_review is True
    assert decision.reason.startswith("[不可判定]")


def test_decide_negative() -> None:
    decision = _decision(
        SubItemVerdict(present=False, confidence=0.9, evidence="画面清晰，未发现缺陷")
    )
    assert decision.is_hazard is False
    assert decision.need_manual_review is False


def test_low_confidence_negative_goes_to_human() -> None:
    """present=false 但把握不足 → 不能当正常放行。"""
    decision = _decision(
        SubItemVerdict(present=False, confidence=0.2, evidence="看不太清")
    )
    assert decision.is_hazard is False
    assert decision.need_manual_review is True
    assert "低置信未发现" in decision.reason


def test_parse_sub_item_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        parse_sub_item_output(
            '{"present": false, "confidence": 0.1, "extra": 1}'
        )
