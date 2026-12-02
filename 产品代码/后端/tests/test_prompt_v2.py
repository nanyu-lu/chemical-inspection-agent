"""提示词 v2：否定清单前置 + 互斥项 + 标注警告 + 证据三段式（不调用模型）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from PIL import Image

from chem_inspect.check_items import (
    PROMPT_V1,
    PROMPT_V2,
    build_sub_item_prompt,
    load_pilot_check_items,
)
from chem_inspect.contracts import FrameRef
from chem_inspect.pipeline import judge_frame_multi
from chem_inspect.prompt import load_taxonomy
from chem_inspect.rules import RuleSet
from chem_inspect.storage import LocalBlobStore

RULES = RuleSet.from_yaml(Path("产品代码/数据与知识/config/hazard_rules.yaml"))
TAXONOMY = load_taxonomy(Path("产品代码/数据与知识/config/hazard_taxonomy.yaml"))
PILOT = load_pilot_check_items(Path("产品代码/数据与知识/config"))


def _spec(sub_code: str):
    assert PILOT is not None
    return next(s for s in PILOT.specs if s.sub_code == sub_code)


def test_pilot_has_siblings_for_multi_sub_item() -> None:
    spec = _spec("11.1")
    assert spec.siblings
    assert any(label.startswith("11.7 ") for label in spec.siblings)
    # 同项本身不应出现在互斥列表里
    assert all(not label.startswith("11.1 ") for label in spec.siblings)


def test_v1_prompt_unchanged_shape() -> None:
    prompt = build_sub_item_prompt(_spec("6.11"), version=PROMPT_V1)
    assert "边界（以下情况不算缺陷）" in prompt
    assert "【否定清单" not in prompt
    assert "【互斥项" not in prompt


def test_v2_prompt_has_negation_and_exclusion() -> None:
    prompt = build_sub_item_prompt(_spec("11.1"), version=PROMPT_V2)
    assert "【判据：必须命中其中一条，才能给 present=true】" in prompt
    assert "【否定清单：出现以下任一情况，一律 present=false】" in prompt
    assert "【互斥项" in prompt
    assert "11.7 " in prompt


def test_v2_prompt_warns_about_annotations() -> None:
    prompt = build_sub_item_prompt(_spec("6.11"), version=PROMPT_V2)
    assert "人工红圈" in prompt
    assert "不是判据" in prompt
    assert "少于 15 个字按无效处理" in prompt


def test_v2_keeps_output_contract() -> None:
    prompt = build_sub_item_prompt(_spec("6.13"), version=PROMPT_V2)
    for key in ("present", "confidence", "evidence", "bbox", "undecidable", "reason"):
        assert f'"{key}"' in prompt


def test_unknown_version_falls_back_to_v1() -> None:
    v1 = build_sub_item_prompt(_spec("6.9"), version=PROMPT_V1)
    other = build_sub_item_prompt(_spec("6.9"), version="whatever")
    assert v1 == other


class RecordingClient:
    """返回固定 JSON，并记录收到的 prompt。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def chat_vision(self, image: bytes, prompt: str, **kwargs: object) -> object:
        self.prompts.append(prompt)
        if "预筛器" in prompt:
            text = '{"items": [{"code": "CI-06", "present": true, "reason": "fake"}, ' \
                '{"code": "CI-11", "present": true, "reason": "fake"}]}'
        else:
            text = '{"present": false, "confidence": 0.2, "evidence": "", ' \
                '"bbox": null, "undecidable": false, "reason": ""}'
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


def test_pipeline_uses_configured_prompt_version(tmp_path: Path) -> None:
    assert PILOT is not None
    v2_pilot = replace(PILOT, prompt_version=PROMPT_V2)
    client = RecordingClient()
    judge_frame_multi(
        _jpeg(),
        frame_ref=FrameRef(
            task_id="T-1",
            point_id="WH-A-03",
            captured_at=datetime.now(UTC),
            frame_uri="local://raw/T-1/a.jpg",
        ),
        point=None,
        client=client,  # type: ignore[arg-type]
        rules=RULES,
        taxonomy=TAXONOMY,
        store=LocalBlobStore(tmp_path / "blobs"),
        model="fake",
        check_items=v2_pilot,
    )
    assert len(client.prompts) == len(v2_pilot.specs) + 1  # +1 次预筛
    assert sum("预筛器" in p for p in client.prompts) == 1
    judge_prompts = [p for p in client.prompts if "预筛器" not in p]
    assert len(judge_prompts) == len(v2_pilot.specs)
    assert all("【否定清单" in p for p in judge_prompts)
