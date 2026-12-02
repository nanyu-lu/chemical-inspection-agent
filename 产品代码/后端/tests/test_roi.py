"""ROI 裁剪复判：配置查找、裁剪放大、bbox 回映射、流水线接入（不调用模型）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from chem_inspect.check_items import load_pilot_check_items
from chem_inspect.contracts import FrameRef
from chem_inspect.pipeline import judge_frame_multi
from chem_inspect.prompt import load_taxonomy
from chem_inspect.roi import RoiBox, RoiConfig, crop_roi, map_norm_bbox
from chem_inspect.rules import RuleSet
from chem_inspect.storage import LocalBlobStore

RULES = RuleSet.from_yaml(Path("产品代码/数据与知识/config/hazard_rules.yaml"))
TAXONOMY = load_taxonomy(Path("产品代码/数据与知识/config/hazard_taxonomy.yaml"))
PILOT = load_pilot_check_items(Path("产品代码/数据与知识/config"))


def test_roi_box_rejects_bad_values() -> None:
    with pytest.raises(ValueError):
        RoiBox.parse([0, 0, 0, 100])
    with pytest.raises(ValueError):
        RoiBox.parse([900, 900, 100, 100])
    with pytest.raises(ValueError):
        RoiBox.parse([0, 0, 100])
    box = RoiBox.parse([100, 200, 300, 400])
    assert box.to_rect(1000, 1000) == (100, 200, 300, 400)


def test_lookup_fallback_order() -> None:
    cfg = RoiConfig(
        entries={
            "WH-A-03|CI-06|6.13": RoiBox(1, 1, 10, 10),
            "WH-A-03|CI-06": RoiBox(2, 2, 20, 20),
            "CI-06|6.13": RoiBox(3, 3, 30, 30),
            "CI-06": RoiBox(4, 4, 40, 40),
        }
    )
    assert cfg.lookup("WH-A-03", "CI-06", "6.13") == RoiBox(1, 1, 10, 10)
    assert cfg.lookup("WH-A-03", "CI-06", "6.9") == RoiBox(2, 2, 20, 20)
    assert cfg.lookup(None, "CI-06", "6.13") == RoiBox(3, 3, 30, 30)
    assert cfg.lookup(None, "CI-06", "6.5") == RoiBox(4, 4, 40, 40)
    assert cfg.lookup("WH-A-03", "CI-11", "11.1") is None


def test_disabled_config_returns_none() -> None:
    cfg = RoiConfig(enabled=False, entries={"CI-06": RoiBox(0, 0, 500, 500)})
    assert cfg.lookup("WH-A-03", "CI-06", "6.13") is None


def test_crop_roi_upscales_short_side() -> None:
    img = Image.effect_noise((2000, 1000), 50).convert("RGB")
    crop, rect = crop_roi(img, RoiBox(0, 0, 500, 500), min_side=640, max_scale=3.0)
    assert rect == (0, 0, 1000, 500)
    assert crop.size == (1280, 640)


def test_crop_roi_does_not_over_upscale() -> None:
    img = Image.new("RGB", (4000, 3000), (120, 120, 120))
    crop, rect = crop_roi(img, RoiBox(0, 0, 100, 100), min_side=640, max_scale=2.0)
    assert rect == (0, 0, 400, 300)
    assert crop.size == (800, 600)


def test_map_norm_bbox_back_to_full() -> None:
    rect = (100, 100, 500, 400)
    assert map_norm_bbox([0, 0, 1000, 1000], rect, (1000, 1000)) == [
        100.0,
        100.0,
        500.0,
        400.0,
    ]
    assert map_norm_bbox([0, 0, 500, 500], rect, (1000, 1000)) == [
        100.0,
        100.0,
        300.0,
        250.0,
    ]
    assert map_norm_bbox(None, rect, (1000, 1000)) is None


class RecordingClient:
    def __init__(self) -> None:
        self.images: list[bytes] = []

    def chat_vision(self, image: bytes, prompt: str, **kwargs: object) -> object:
        self.images.append(image)
        text = json.dumps(
            {
                "present": True,
                "confidence": 0.9,
                "evidence": "左上角法兰有螺栓空位，螺纹见锈蚀，命中判据 (a)",
                "bbox": [0, 0, 1000, 1000],
                "undecidable": False,
                "reason": "",
            },
            ensure_ascii=False,
        )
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


def _frame() -> bytes:
    img = Image.effect_noise((2000, 1600), 55).convert("RGB")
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


def _run(tmp_path: Path, roi: RoiConfig | None):
    client = RecordingClient()
    assert PILOT is not None
    outcomes = judge_frame_multi(
        _frame(),
        frame_ref=_ref(),
        point=None,
        client=client,  # type: ignore[arg-type]
        rules=RULES,
        taxonomy=TAXONOMY,
        store=LocalBlobStore(tmp_path / "blobs"),
        model="fake",
        check_items=PILOT,
        roi=roi,
    )
    return client, outcomes


def test_pipeline_applies_roi_and_maps_bbox(tmp_path: Path) -> None:
    roi = RoiConfig(entries={"WH-A-03|CI-06|6.13": RoiBox(250, 250, 750, 750)})
    client, outcomes = _run(tmp_path, roi)
    by_sub = {o.event.verdict.sub_item_code: o for o in outcomes}
    assert set(by_sub) >= {"6.11", "6.13", "6.9"}

    # 6.13 送的是 ROI 裁剪图（原图 2000×1600 的中间 1000×800），其它子项送整帧 1600
    sizes = sorted(max(Image.open(BytesIO(raw)).size) for raw in client.images)
    assert 1000 in sizes, f"应有一张 ROI 裁剪图（1000px），实际 {sizes}"
    assert 1600 in sizes, f"应有整帧图（1600px），实际 {sizes}"

    ev = by_sub["6.13"].event
    assert ev.detections, "6.13 应有 detection"
    bbox = ev.detections[0].bbox
    assert bbox == pytest.approx([250.0, 250.0, 750.0, 750.0], abs=1.5)

    crop_path = LocalBlobStore(tmp_path / "blobs").resolve(
        ev.verdict.evidence_crop_uri or ""
    )
    assert crop_path.exists()
    with Image.open(crop_path) as im:
        # 证据图来自原图（2000×1600）裁剪，不会超过原图
        assert max(im.size) <= 2000


def test_pipeline_without_roi_uses_full_frame(tmp_path: Path) -> None:
    client, outcomes = _run(tmp_path, None)
    sizes = []
    for raw in client.images:
        with Image.open(BytesIO(raw)) as im:
            sizes.append(max(im.size))
    assert len(set(sizes)) == 1  # 同一帧所有子项用同一张工作图
    assert sizes[0] in (1280, 1600)

    ev = next(o for o in outcomes if o.event.verdict.sub_item_code == "6.13").event
    assert ev.detections[0].bbox == [0, 0, 1000, 1000]

