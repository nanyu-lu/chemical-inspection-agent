"""crop-and-verify：裁剪、解析、换模型复核、流水线降级（不调用真实模型）。"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from chem_inspect.check_items import load_pilot_check_items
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
PILOT = load_pilot_check_items(Path("产品代码/数据与知识/config"))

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
    assert PILOT is not None
    # 关闭 bbox 仲裁：本文件只验证 "裁剪-复核" 行为，mock 的 9 个子项共用同一 bbox，
    # 开着仲裁会把它们并成一条，掩盖复核逻辑。
    pilot = replace(PILOT, dedupe_iou=2.0)
    return judge_frame_multi(
        _frame(),
        frame_ref=_ref(),
        point=None,
        client=client,
        rules=RULES,
        taxonomy=TAXONOMY,
        store=LocalBlobStore(tmp_path / "blobs"),
        model="qwen3-vl-plus",
        check_items=pilot,
        verify_model=verify_model,
    )


def test_verify_rejection_downgrades_hazard(tmp_path: Path) -> None:
    reject = json.dumps(
        {"confirmed": False, "confidence": 0.15, "reason": "裁到的是背景墙"},
        ensure_ascii=False,
    )
    client = MixedClient(reject)
    outcomes = _run(tmp_path, client, "qwen3.5-omni-plus")

    assert client.calls.count("qwen3-vl-plus") == len(PILOT.specs) + 1  # +1 次预筛
    assert client.calls.count("qwen3.5-omni-plus") > 0

    downgraded = [
        o for o in outcomes if o.event.verdict.reason.startswith("[二次确认未通过]")
    ]
    assert downgraded, "应有子项被降级"
    for outcome in downgraded:
        verdict = outcome.event.verdict
        assert verdict.is_hazard is False
        assert verdict.need_manual_review is True
        assert verdict.level is None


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
    assert len(client.calls) == len(PILOT.specs) + 1  # 预筛 1 次 + 9 个子项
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
