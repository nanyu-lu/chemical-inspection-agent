"""图像质量门禁 + 分辨率分档（P0 ①②）。

标定依据：第一批 94 张实测 edge_mean 最小 8.68、p05 10.59；
高斯模糊 r=3 降到 4.78；纯色图约 1.0。因此门禁下限取 5.0。
"""

from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageFilter

from chem_inspect.catalog import catalog_specs
from chem_inspect.contracts import FrameRef
from chem_inspect.imaging import (
    DEFAULT_LONG_SIDE,
    LONG_SIDE_DETAIL,
    assess_quality,
    choose_long_side,
    preprocess,
)
from chem_inspect.pipeline import judge_frame, judge_frame_multi
from chem_inspect.prompt import load_taxonomy
from chem_inspect.rules import RuleSet
from chem_inspect.storage import LocalBlobStore

RULES = RuleSet.from_yaml(Path("产品代码/数据与知识/config/hazard_rules.yaml"))
TAXONOMY = load_taxonomy(Path("产品代码/数据与知识/config/hazard_taxonomy.yaml"))
SPECS = tuple(spec for spec in catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml"))
              if spec.sub_code in {"6.11", "6.13", "6.9"})


class SpyClient:
    """任何调用都记一笔；门禁生效时调用次数必须是 0。"""

    def __init__(self) -> None:
        self.calls = 0

    def chat_vision(self, *args: object, **kwargs: object) -> object:
        self.calls += 1
        raise AssertionError("质量门禁未生效：不应该调用模型")


def _textured(size: tuple[int, int] = (800, 600)) -> Image.Image:
    """噪声图：亮度中等、对比度高、边缘强，等价于「能看清的现场图」。"""
    return Image.effect_noise(size, 60).convert("RGB")


def _jpeg(img: Image.Image) -> bytes:
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def _ref() -> FrameRef:
    return FrameRef(
        task_id="T-1",
        point_id="WH-A-03",
        captured_at=datetime.now(UTC),
        frame_uri="local://raw/T-1/a.jpg",
    )


def test_quality_accepts_textured_image() -> None:
    report = assess_quality(_textured())
    assert report.ok is True
    assert report.reasons == ()
    assert report.edge_mean > 5.0


def test_quality_rejects_flat_image() -> None:
    report = assess_quality(Image.new("RGB", (800, 600), (128, 128, 128)))
    assert report.ok is False
    assert any("模糊" in r for r in report.reasons)


def test_quality_rejects_blurred_image() -> None:
    blurred = _textured().filter(ImageFilter.GaussianBlur(6))
    report = assess_quality(blurred)
    assert report.ok is False
    assert any("模糊" in r for r in report.reasons)


def test_quality_rejects_dark_image() -> None:
    dark = Image.new("RGB", (800, 600), (10, 10, 10))
    report = assess_quality(dark)
    assert report.ok is False
    assert any("过暗" in r for r in report.reasons)


def test_quality_rejects_overexposed_image() -> None:
    bright = Image.new("RGB", (800, 600), (252, 252, 252))
    report = assess_quality(bright)
    assert report.ok is False
    assert any("过曝" in r for r in report.reasons)


def test_quality_rejects_tiny_image() -> None:
    report = assess_quality(_textured((200, 150)))
    assert report.ok is False
    assert any("分辨率过低" in r for r in report.reasons)


def test_choose_long_side_uses_detail_tier() -> None:
    assert choose_long_side("近景，能看清丝扣") == LONG_SIDE_DETAIL
    assert choose_long_side("近景，能看清铭牌 EX 标识") == LONG_SIDE_DETAIL
    assert choose_long_side("全景，目标占画面 1/5") == DEFAULT_LONG_SIDE
    assert choose_long_side(None) == DEFAULT_LONG_SIDE


def test_choose_long_side_never_downgrades_configured() -> None:
    assert choose_long_side("近景", configured=2048) == 2048
    assert choose_long_side("近景", configured=900) == LONG_SIDE_DETAIL


def test_preprocess_applies_tier_to_work_image() -> None:
    data = _jpeg(_textured((2400, 1800)))
    plain = preprocess(data)
    assert plain.long_side == DEFAULT_LONG_SIDE
    assert max(plain.work.size) == DEFAULT_LONG_SIDE

    detail = preprocess(data, observation="近景，能看清丝扣")
    assert detail.long_side == LONG_SIDE_DETAIL
    assert max(detail.work.size) == LONG_SIDE_DETAIL


def test_judge_frame_quality_gate_skips_model(tmp_path: Path) -> None:
    client = SpyClient()
    outcome = judge_frame(
        _jpeg(Image.new("RGB", (800, 600), (128, 128, 128))),
        frame_ref=_ref(),

        client=client,  # type: ignore[arg-type]
        rules=RULES,
        taxonomy=TAXONOMY,
        store=LocalBlobStore(tmp_path / "blobs"),
        model="mock-vl",
        quality_gate=True,
    )
    assert client.calls == 0
    assert outcome.ok is False
    assert "图像质量不合格" in (outcome.error or "")
    verdict = outcome.event.verdict
    assert verdict.is_hazard is False
    assert verdict.need_manual_review is True
    assert verdict.detection_mode == "quality_gate"
    assert outcome.event.engine.degraded is True


def test_judge_multi_quality_gate_emits_single_event(tmp_path: Path) -> None:
    client = SpyClient()
    outcomes = judge_frame_multi(
        _jpeg(Image.new("RGB", (800, 600), (128, 128, 128))),
        frame_ref=_ref(),

        client=client,  # type: ignore[arg-type]
        rules=RULES,
        taxonomy=TAXONOMY,
        store=LocalBlobStore(tmp_path / "blobs"),
        model="mock-vl",
        catalog=SPECS,
        quality_gate=True,
    )
    assert client.calls == 0
    assert len(outcomes) == 1
    assert outcomes[0].event.verdict.detection_mode == "quality_gate"


def test_quality_gate_disabled_still_calls_model(tmp_path: Path) -> None:
    from chem_inspect.llm.mock import MockClient

    mock = MockClient()
    outcomes = judge_frame_multi(
        _jpeg(Image.new("RGB", (800, 600), (128, 128, 128))),
        frame_ref=_ref(),

        client=mock,
        rules=RULES,
        taxonomy=TAXONOMY,
        store=LocalBlobStore(tmp_path / "blobs"),
        model="mock-vl",
        catalog=SPECS,
        quality_gate=False,
    )
    assert mock.calls and outcomes
