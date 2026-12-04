"""crop-and-verify：裁剪、解析、换模型复核、流水线降级（不调用真实模型）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from chem_inspect.catalog import catalog_specs
from chem_inspect.contracts import FrameRef
from chem_inspect.pipeline import judge_frame_multi
from chem_inspect.prompt import load_taxonomy
from chem_inspect.rules import RuleSet
from chem_inspect.storage import LocalBlobStore
from chem_inspect.verify import (
    build_verify_prompt,
    crop_for_verify,
    parse_verify_output,
    verify_bbox,
)

RULES = RuleSet.from_yaml(Path("产品代码/数据与知识/config/hazard_rules.yaml"))
TAXONOMY = load_taxonomy(Path("产品代码/数据与知识/config/hazard_taxonomy.yaml"))
SPECS = tuple(spec for spec in catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml"))
              if spec.sub_code in {"6.11", "6.13", "6.9"})

HAZARD_JSON = json.dumps(
    {
        "present": True,
        "confidence": 0.95,
        "evidence": "画面中央法兰有两处螺栓空位，螺纹见锈蚀，命中判据 (a)",
        "bbox": [400, 300, 600, 500],
        "undecidable": False,
        "reason": "",
    },
    ensure_ascii=False,
)


PRESCREEN_JSON = json.dumps(
    {
        "items": [
            {"code": "CI-06", "present": True, "reason": "画面中央有法兰与周向螺栓"},
            {"code": "CI-11", "present": True, "reason": "左侧有防爆接线盒"},
        ]
    },
    ensure_ascii=False,
)


def test_build_verify_prompt_carries_criteria_and_warning() -> None:
    prompt = build_verify_prompt("螺栓缺失", "法兰孔空置", "保温层遮挡不算")
    assert "螺栓缺失" in prompt
    assert "法兰孔空置" in prompt
    assert "保温层遮挡不算" in prompt
    assert "标注" in prompt
    assert '"confirmed"' in prompt


def test_crop_for_verify_pads_and_upscales() -> None:
    img = Image.effect_noise((1000, 800), 50).convert("RGB")
    crop, rect = crop_for_verify(img, [400, 300, 600, 500], padding=0.25)
    # 外扩 25%：x 350~650（宽 300），y 200~440（高 240）
    assert rect == (350, 200, 650, 440)
    # 短边 240 → 放大 2× 到 480
    assert min(crop.size) == 480


def test_crop_for_verify_rejects_bad_bbox() -> None:
    img = Image.new("RGB", (500, 500), (100, 100, 100))
    with pytest.raises(ValueError):
        crop_for_verify(img, [0, 0, 0, 100])


def test_parse_verify_output_tolerates_fence_and_clamps() -> None:
    out = parse_verify_output(
        '```json\n{"confirmed": true, "confidence": 1.4, "reason": "ok"}\n```'
    )
    assert out.confirmed is True
    assert out.confidence == pytest.approx(1.0)
    assert out.available is True


def test_parse_verify_output_rejects_non_object() -> None:
    with pytest.raises(TypeError):
        parse_verify_output("[1,2]")


def _frame() -> bytes:
    buf = BytesIO()
    Image.effect_noise((1000, 800), 55).convert("RGB").save(buf, format="JPEG", quality=88)
    return buf.getvalue()


class FakeVerifier:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    def chat_vision(self, image: bytes, prompt: str, **kwargs: object) -> object:
        if self.fail:
            raise RuntimeError("upstream timeout")
        return type(
            "R",
            (),
            {
                "text": json.dumps(
                    {"confirmed": False, "confidence": 0.2, "reason": "背景墙"},
                    ensure_ascii=False,
                ),
                "model": "fake",
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "latency_ms": 1,
            },
        )()


def test_verify_bbox_unavailable_does_not_raise() -> None:
    out = verify_bbox(
        _frame(),
        [400, 300, 600, 500],
        client=FakeVerifier(fail=True),  # type: ignore[arg-type]
        model="fake",
        name="x",
        criteria="y",
        boundary="z",
    )
    assert out.available is False
    assert out.confirmed is False


class MixedClient:
    """主判定返回"隐患 + bbox"；二次确认按配置返回。"""

    def __init__(self, verify_text: str) -> None:
        self.verify_text = verify_text
        self.calls: list[str] = []

    def chat_vision(self, image: bytes, prompt: str, **kwargs: object) -> object:
        model = str(kwargs.get("model", ""))
        self.calls.append(model)
        if "这一小块里" in prompt:
            text = self.verify_text
        elif "预筛器" in prompt:
            text = PRESCREEN_JSON
        else:
            text = HAZARD_JSON
        return type(
            "R",
            (),
            {
                "text": text,
                "model": model,
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "latency_ms": 1,
            },
        )()


def _ref() -> FrameRef:
    return FrameRef(
        task_id="T-1",
        point_id="WH-A-03",
        captured_at=datetime.now(UTC),
        frame_uri="local://raw/T-1/a.jpg",
    )


def _run(tmp_path: Path, client, verify_model: str | None):
    return judge_frame_multi(
        _frame(),
        frame_ref=_ref(),

        client=client,
        rules=RULES,
        taxonomy=TAXONOMY,
        store=LocalBlobStore(tmp_path / "blobs"),
        model="qwen3-vl-plus",
        direct_specs=SPECS,
        verify_model=verify_model,
    )


def test_verify_rejection_retains_finding_for_review(tmp_path: Path) -> None:
    reject = json.dumps(
        {"confirmed": False, "confidence": 0.15, "reason": "裁到的是背景墙"},
        ensure_ascii=False,
    )
    client = MixedClient(reject)
    outcomes = _run(tmp_path, client, "qwen3.5-omni-plus")

    assert client.calls.count("qwen3-vl-plus") == len(SPECS)
    assert client.calls.count("qwen3.5-omni-plus") > 0

    hazards = [outcome.event.verdict for outcome in outcomes if outcome.event.verdict.is_hazard]
    assert hazards
    assert all(verdict.need_manual_review and "复核结论不一致" in verdict.reason
               for verdict in hazards)


def test_verify_confirmation_keeps_hazard(tmp_path: Path) -> None:
    accept = json.dumps(
        {"confirmed": True, "confidence": 0.93, "reason": "确实有螺栓空位"},
        ensure_ascii=False,
    )
    client = MixedClient(accept)
    outcomes = _run(tmp_path, client, "qwen3.5-omni-plus")
    hazards = [o for o in outcomes if o.event.verdict.is_hazard]
    assert hazards, "确认通过时应保留隐患"
    assert all("二次确认通过" in o.event.verdict.reason for o in hazards)


def test_verify_disabled_makes_no_extra_calls(tmp_path: Path) -> None:
    client = MixedClient("{}")
    outcomes = _run(tmp_path, client, None)
    assert len(client.calls) == len(SPECS)
    assert all(m == "qwen3-vl-plus" for m in client.calls)
    assert any(o.event.verdict.is_hazard for o in outcomes)


def test_verify_unavailable_keeps_hazard_but_marks_review(tmp_path: Path) -> None:
    client = MixedClient("not-json")
    outcomes = _run(tmp_path, client, "qwen3.5-omni-plus")
    hazards = [o for o in outcomes if o.event.verdict.is_hazard]
    assert hazards, "二次确认不可用时保留原隐患"
    assert any(
        "二次确认不可用" in o.event.verdict.reason
        and o.event.verdict.need_manual_review
        for o in hazards
    )
