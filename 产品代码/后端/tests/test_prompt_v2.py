"""提示词 v2：否定清单前置 + 互斥项 + 标注警告 + 证据三段式（不调用模型）。"""

from __future__ import annotations

from dataclasses import replace

from io import BytesIO
from pathlib import Path

from PIL import Image

from chem_inspect.catalog import catalog_specs
from chem_inspect.check_items import (
    PROMPT_V1,
    PROMPT_V2,
    build_sub_item_prompt,
)
from chem_inspect.prompt import load_taxonomy
from chem_inspect.rules import RuleSet

RULES = RuleSet.from_yaml(Path("产品代码/数据与知识/config/hazard_rules.yaml"))
TAXONOMY = load_taxonomy(Path("产品代码/数据与知识/config/hazard_taxonomy.yaml"))
SPECS = tuple(spec for spec in catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml")))


def _spec(sub_code: str):
    return next(s for s in SPECS if s.sub_code == sub_code)




def test_v1_prompt_unchanged_shape() -> None:
    prompt = build_sub_item_prompt(_spec("6.11"), version=PROMPT_V1)
    assert "边界（以下情况不算缺陷）" in prompt
    assert "【否定清单" not in prompt
    assert "【互斥项" not in prompt


def test_v2_prompt_has_negation_and_exclusion() -> None:
    spec = replace(_spec("11.1"), siblings=("11.7 防爆格兰头脱落",))
    prompt = build_sub_item_prompt(spec, version=PROMPT_V2)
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
