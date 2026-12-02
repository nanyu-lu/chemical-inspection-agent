"""预筛 + 同一处缺陷仲裁：不联网，用 Mock 客户端验证两道防重复的闸门。

背景（线上实测问题）：
- 每个子项单独提问，模型倾向「在这张图里找到本项缺陷」；
- 结果一张图冒出两条问题，其中一条大类、小项都不对。

两道闸门：
1. 预筛：先 1 次调用问「画面里有没有这类设备」，没有就整类跳过；
2. 仲裁：同一处缺陷（bbox 重合）被多个子项报出时只留最可信的一条。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from PIL import Image

from chem_inspect.check_items import build_prescreen_prompt, load_pilot_check_items
from chem_inspect.contracts import (
    Detection,
    EngineInfo,
    FrameRef,
    HazardEvent,
    Verdict,
)
from chem_inspect.llm.mock import MockClient
from chem_inspect.pipeline import (
    JudgeOutcome,
    arbitrate_outcomes,
    judge_frame_multi,
    parse_prescreen_output,
)
from chem_inspect.prompt import load_taxonomy
from chem_inspect.rules import RuleSet
from chem_inspect.storage import LocalBlobStore

RULES = RuleSet.from_yaml(Path("产品代码/数据与知识/config/hazard_rules.yaml"))
TAXONOMY = load_taxonomy(Path("产品代码/数据与知识/config/hazard_taxonomy.yaml"))
PILOT = load_pilot_check_items(Path("产品代码/数据与知识/config"))


def _image_bytes() -> bytes:
    img = Image.effect_noise((320, 240), 40).convert("RGB")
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


def _prescreen_json(*, present: list[str]) -> str:
    return json.dumps(
        {
            "items": [
                {"code": "CI-06", "present": "CI-06" in present, "reason": "mock"},
                {"code": "CI-11", "present": "CI-11" in present, "reason": "mock"},
            ]
        },
        ensure_ascii=False,
    )


def _run(tmp_path: Path, client: MockClient, trace: list[dict] | None = None):
    assert PILOT is not None
    return judge_frame_multi(
        _image_bytes(),
        frame_ref=_ref(),
        point=None,
        client=client,
        rules=RULES,
        taxonomy=TAXONOMY,
        store=LocalBlobStore(tmp_path / "blobs"),
        model="mock-vl",
        check_items=PILOT,
        trace_sink=trace,
    )


def test_prescreen_prompt_lists_anchors() -> None:
    assert PILOT is not None
    prompt = build_prescreen_prompt(PILOT.prescreen_anchors)
    assert "预筛器" in prompt
    assert "CI-06" in prompt and "CI-11" in prompt
    assert "不判断缺陷" in prompt
    # 不能带「只判断一个检查项」，否则模型会照子项契约回答
    assert "只判断一个检查项" not in prompt


def test_parse_prescreen_output_ignores_extra_fields() -> None:
    parsed = parse_prescreen_output(
        '{"items": [{"code": "CI-06", "present": true, "reason": "x", "extra": 1}]}'
    )
    assert parsed.items[0].code == "CI-06"
    assert parsed.items[0].present is True


def test_prescreen_skips_item_not_in_frame(tmp_path: Path) -> None:
    """画面里只有法兰：防爆电气的 6 个子项一次都不调。"""
    client = MockClient(prescreen_json=_prescreen_json(present=["CI-06"]))
    trace: list[dict] = []
    outcomes = _run(tmp_path, client, trace)

    assert len(outcomes) == 3
    assert {o.event.verdict.check_item_code for o in outcomes} == {"CI-06"}
    # 1 次预筛 + 3 个子项
    assert len(client.calls) == 4
    dispatch = next(step for step in trace if step["step"] == "dispatch")
    assert set(dispatch["sub_items"]) == {"6.11", "6.13", "6.9"}
    prescreen = next(step for step in trace if step["step"] == "prescreen")
    assert prescreen["kept"] == ["CI-06"]
    assert prescreen["skipped"] == ["CI-11"]


def test_prescreen_no_target_makes_no_further_calls(tmp_path: Path) -> None:
    """画面里两个大类都没有：不硬找缺陷，出一条「无判定对象」转人工。"""
    client = MockClient(prescreen_json=_prescreen_json(present=[]))
    trace: list[dict] = []
    outcomes = _run(tmp_path, client, trace)

    assert len(client.calls) == 1
    assert len(outcomes) == 1
    verdict = outcomes[0].event.verdict
    assert verdict.is_hazard is False
    assert verdict.need_manual_review is True
    assert verdict.reason.startswith("[预筛]")
    assert outcomes[0].ok is True
    assert any(step["step"] == "prescreen_skip" for step in trace)


def test_prescreen_failure_falls_back_to_all_specs(tmp_path: Path) -> None:
    """预筛解析失败不能把整帧判成「无目标」，必须退回全量判定。"""
    client = MockClient(prescreen_json="not-json")
    trace: list[dict] = []
    outcomes = _run(tmp_path, client, trace)

    assert len(outcomes) == 9
    assert len(client.calls) == 1 + 9
    prescreen = next(step for step in trace if step["step"] == "prescreen")
    assert prescreen["ok"] is False
    assert "JSONDecodeError" in prescreen["error"]


def _hazard_outcome(
    sub_code: str, confidence: float, bbox: list[float] | None
) -> JudgeOutcome:
    verdict = Verdict(
        is_hazard=True,
        hazard_type=f"CI-06/{sub_code}",
        level="中",
        confidence=confidence,
        reason=f"{sub_code} 命中判据",
        check_item_code="CI-06",
        sub_item_code=sub_code,
        check_item_name=f"法兰/{sub_code}",
    )
    detections = (
        []
        if bbox is None
        else [
            Detection(
                hazard_type=f"CI-06/{sub_code}",
                score=confidence,
                bbox=bbox,
                bbox_space="norm1000",
            )
        ]
    )
    event = HazardEvent(
        frame_ref=_ref(),
        verdict=verdict,
        engine=EngineInfo(
            model_id="mock-vl", prompt_version="pilot-v1", rule_version="test"
        ),
        detections=detections,
    )
    return JudgeOutcome(event=event)


def test_arbitrate_merges_same_defect() -> None:
    """同一位置和同一类缺陷 → 只留置信高的一条。"""
    text = _hazard_outcome("6.11", 0.92, [100, 100, 300, 300])
    seal = _hazard_outcome("6.11", 0.61, [110, 105, 305, 290])
    outcomes = arbitrate_outcomes([text, seal], iou_threshold=0.5)

    kept = [o for o in outcomes if o.event.verdict.is_hazard]
    assert [o.event.verdict.sub_item_code for o in kept] == ["6.11"]
    assert seal.event.verdict.is_hazard is False
    assert seal.event.verdict.level is None
    assert seal.event.verdict.need_manual_review is True
    assert seal.event.verdict.reason.startswith("[重复判定·已并入 6.11")


def test_arbitrate_keeps_two_distinct_defects() -> None:
    """同一部位的不同缺陷应各自保留。"""
    left = _hazard_outcome("6.11", 0.9, [0, 0, 200, 200])
    right = _hazard_outcome("6.13", 0.85, [0, 0, 200, 200])
    outcomes = arbitrate_outcomes([left, right], iou_threshold=0.5)
    assert sum(1 for o in outcomes if o.event.verdict.is_hazard) == 2


def test_arbitrate_keeps_hazards_without_bbox() -> None:
    """没有 bbox 时无法判断是否同一处，保守起见都保留（各自转人工复核）。"""
    first = _hazard_outcome("6.11", 0.7, None)
    second = _hazard_outcome("6.13", 0.8, None)
    outcomes = arbitrate_outcomes([first, second], iou_threshold=0.5)
    assert sum(1 for o in outcomes if o.event.verdict.is_hazard) == 2


def test_arbitrate_containment_merges_big_small_box() -> None:
    """整片法兰（大框）vs 单颗螺母（小框）：IoU 只有 0.11，靠包含度合并。"""
    big = _hazard_outcome("6.11", 0.9, [100, 100, 700, 700])       # 大框
    small = _hazard_outcome("6.11", 0.6, [300, 300, 400, 400])      # 完全落在大框内
    outcomes = arbitrate_outcomes([big, small], iou_threshold=0.5, contain_threshold=0.7)
    kept = [o for o in outcomes if o.event.verdict.is_hazard]
    assert [o.event.verdict.sub_item_code for o in kept] == ["6.11"]
    assert "重复判定" in small.event.verdict.reason


def test_arbitrate_containment_can_be_disabled() -> None:
    """contain_threshold=0 时退回纯 IoU 判重，大框套小框不合并。"""
    big = _hazard_outcome("6.11", 0.9, [100, 100, 700, 700])
    small = _hazard_outcome("6.11", 0.6, [300, 300, 400, 400])
    outcomes = arbitrate_outcomes([big, small], iou_threshold=0.5, contain_threshold=0.0)
    assert sum(1 for o in outcomes if o.event.verdict.is_hazard) == 2


def test_prescreen_other_channel_emits_review_event(tmp_path: Path) -> None:
    """清单外隐患：预筛 other_present=true → 出一条「清单外·待归类」转人工。"""
    payload = {
        "items": [{"code": "CI-06", "present": False, "reason": "画面里没有法兰"}],
        "other_present": True,
        "other_desc": "电缆桥架盖板缺失，左上角电缆裸露",
    }
    outcomes = _run(tmp_path, MockClient(prescreen_json=json.dumps(payload, ensure_ascii=False)))
    others = [o for o in outcomes if "[清单外" in (o.event.verdict.reason or "")]
    assert len(others) == 1
    assert others[0].event.verdict.is_hazard is False
    assert others[0].event.verdict.need_manual_review is True
    assert "电缆桥架盖板缺失" in others[0].event.verdict.reason




def _scene(**fields):
    return {
        "dimensions": {name: {"status": "not_visible"} for name in
                       ("people", "equipment", "materials", "environment")},
        **fields,
    }


def _complete_screen(prompt, judgments=()):
    criteria, _ = json.JSONDecoder().raw_decode(prompt.split("待筛查编号及判据：", 1)[1])
    judgments = [row for row in judgments if row["code"] in criteria]
    codes = {row["code"] for row in judgments}
    return {"judgments": list(judgments), "not_applicable": [code for code in criteria if code not in codes]}


def test_full_catalog_falls_back_to_open_inspection(tmp_path):
    from chem_inspect.catalog import catalog_specs
    from chem_inspect.llm.base import LLMResult

    catalog = catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml"))
    assert len(catalog) == 586
    assert len({spec.item_code for spec in catalog}) == 45

    class Client(MockClient):
        def chat_vision(self, image, prompt, **kwargs):
            if "只返回 JSON" in prompt and '"groups"' in prompt:
                assert "CI-01" in prompt and "CI-45" in prompt
                content = _scene(groups=[], text=[{"text": "测试水印", "kind": "overlay", "bbox": [0, 0, 200, 80]}])
            else:
                assert "测试水印" in prompt and "类别线索：[]" in prompt
                content = {"findings": [{"title": "疑似固定异常", "evidence": "支架下方可见缺失固定件",
                                         "confidence": 0.8, "bbox": [200, 200, 500, 600]}]}
            return LLMResult(json.dumps(content), "stub", 1)

    trace = []
    outcomes = judge_frame_multi(
        _image_bytes(), frame_ref=_ref(), point=None, client=Client(),
        rules=RULES, taxonomy=TAXONOMY, store=LocalBlobStore(tmp_path),
        model="stub", check_items=PILOT, trace_sink=trace, catalog=catalog,
    )
    event = outcomes[0].event
    assert event.verdict.is_hazard and event.verdict.need_manual_review
    assert event.verdict.check_item_name == "疑似固定异常"
    assert event.verdict.evidence_crop_uri
    assert any(entry["step"] == "open_inspection" for entry in trace)


def test_catalog_checks_nonpilot_candidate_alongside_open_scan(tmp_path):
    from threading import Event

    from chem_inspect.catalog import catalog_specs
    from chem_inspect.llm.base import LLMResult

    open_started = Event()

    class Client(MockClient):
        def chat_vision(self, image, prompt, **kwargs):
            if '"groups"' in prompt:
                data = _scene(groups=["CI-02"], text=[])
            elif '"judgments"' in prompt:
                assert open_started.wait(timeout=2), "开放识别应与目录筛选并行"
                assert "CI-02/" in prompt
                data = _complete_screen(prompt, [{"code": "CI-02/2.8", "present": True,
                                                  "confidence": 0.60, "evidence": "可见裂纹",
                                                  "bbox": [200, 200, 550, 650]}])
            elif '"findings"' in prompt:
                open_started.set()
                assert "爆破片" in prompt
                data = {"findings": []}
            else:
                assert "正常对照案例" in prompt
                data = {"present": True, "confidence": 0.85, "reason": "表面裂纹",
                        "evidence": "中央可见明显裂纹", "bbox": [200, 200, 550, 650]}
            return LLMResult(json.dumps(data), "stub", 1)

    trace = []
    outcomes = judge_frame_multi(
        _image_bytes(), frame_ref=_ref(), point=None, client=Client(),
        rules=RULES, taxonomy=TAXONOMY, store=LocalBlobStore(tmp_path),
        model="stub", check_items=PILOT, trace_sink=trace,
        catalog=catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml")),
        references={"CI-02/2.8": [{"id": "sample", "batch": "测试", "label": "正常对照案例",
                                   "kind": "normal", "reviewed": "yes", "ocr": ""}]},
    )
    assert [outcome.event.verdict.sub_item_code for outcome in outcomes] == ["2.8"]
    assert outcomes[0].event.verdict.is_hazard
    assert any(step["step"] == "samples" and step["refs"] == ["sample"] for step in trace)


def test_open_scan_without_visible_anomaly_returns_normal_result(tmp_path):
    from chem_inspect.catalog import catalog_specs
    from chem_inspect.llm.base import LLMResult

    class Client(MockClient):
        def chat_vision(self, image, prompt, **kwargs):
            body = _scene(groups=[], text=[]) if '"groups"' in prompt else {
                "findings": [], "limitation": "",
            }
            return LLMResult(json.dumps(body), "stub", 1)

    outcomes = judge_frame_multi(
        _image_bytes(), frame_ref=_ref(), point=None, client=Client(),
        rules=RULES, taxonomy=TAXONOMY, store=LocalBlobStore(tmp_path),
        model="stub", check_items=PILOT, catalog=catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml")),
    )
    assert len(outcomes) == 1
    verdict = outcomes[0].event.verdict
    assert not verdict.is_hazard and not verdict.need_manual_review
    assert verdict.reason == "本图可见范围内未发现明显异常"
    assert verdict.evidence_crop_uri


def test_overlapping_open_finding_requires_same_issue_to_merge():
    known = _hazard_outcome("6.11", 0.70, [100, 100, 300, 300])
    overlapping = _hazard_outcome("open", 0.95, [100, 100, 300, 300])
    independent = _hazard_outcome("open", 0.90, [700, 700, 900, 900])
    for outcome in (overlapping, independent):
        outcome.event.verdict.sub_item_code = None

    arbitrate_outcomes([overlapping, independent, known], prefer_catalog=True)

    assert known.event.verdict.is_hazard
    assert overlapping.event.verdict.is_hazard
    assert independent.event.verdict.is_hazard


def test_batch_judgment_skips_redundant_calls_and_verifies_unique_findings(tmp_path, monkeypatch):
    from threading import Barrier

    from chem_inspect.catalog import catalog_specs
    from chem_inspect.llm.base import LLMResult
    from chem_inspect.verify import VerifyResult

    calls = []
    boxes = []
    concurrent = Barrier(2, timeout=3)

    class Client(MockClient):
        def chat_vision(self, image, prompt, **kwargs):
            if '"groups"' in prompt:
                calls.append("scan")
                data = _scene(groups=["CI-02"], text=[])
            elif '"judgments"' in prompt:
                calls.append("batch")
                data = _complete_screen(prompt, [
                    {"code": "CI-02/2.8", "present": True, "confidence": 0.90,
                     "title": "裂纹", "evidence": "左侧可见裂纹", "bbox": [80, 100, 380, 450]},
                ])
            elif '"findings"' in prompt:
                calls.append("open")
                data = {"findings": [
                    {"title": "裂纹", "evidence": "左侧可见裂纹", "confidence": 0.97,
                     "bbox": [80, 100, 380, 450]},
                    {"title": "固定件缺失", "evidence": "右侧缺一个固定件", "confidence": 0.93,
                     "bbox": [600, 120, 930, 480]},
                ]}
            else:
                raise AssertionError("清楚的初判无需再做逐项调用")
            return LLMResult(json.dumps(data), "stub", 1)

    def verify(image, bbox, **kwargs):
        boxes.append(bbox)
        concurrent.wait()
        return VerifyResult(confirmed=True, confidence=0.9, reason="局部图片支持")

    monkeypatch.setattr("chem_inspect.pipeline.verify_bbox", verify)
    outcomes = judge_frame_multi(
        _image_bytes(), frame_ref=_ref(), point=None, client=Client(),
        rules=RULES, taxonomy=TAXONOMY, store=LocalBlobStore(tmp_path),
        model="stub", verify_model="verify", check_items=PILOT,
        catalog=catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml")),
    )
    assert sorted(calls) == ["batch", "batch", "open", "scan"]
    assert sorted(boxes) == [[80, 100, 380, 450], [600, 120, 930, 480]]
    assert sum(outcome.event.verdict.is_hazard for outcome in outcomes) == 2


def test_catalog_routes_multiple_groups_and_retains_local_finding_after_conflict(tmp_path, monkeypatch):
    from chem_inspect.catalog import catalog_specs
    from chem_inspect.imaging import load_image
    from chem_inspect.llm.base import LLMResult
    from chem_inspect.verify import VerifyResult

    checked_groups = []
    trace = []

    class Client(MockClient):
        def chat_vision(self, image, prompt, **kwargs):
            if '"groups"' in prompt:
                body = _scene(groups=["CI-02", "CI-06"], objects=[
                    {"kind": "person", "bbox": [100, 200, 200, 300]},
                    {"kind": "pipe", "group": "CI-06", "bbox": [600, 600, 800, 800]},
                ])
            elif '"judgments"' in prompt:
                assert ("CI-02/" in prompt) != ("CI-06/" in prompt)
                checked_groups.append("CI-02" if "CI-02/" in prompt else "CI-06")
                body = _complete_screen(prompt)
            elif "逐人检查安全帽" in prompt:
                assert load_image(image).width < 100
                body = {"findings": [{"title": "未戴安全帽", "confidence": 0.31,
                                      "evidence": "可见头顶裸露", "bbox": [200, 200, 600, 600]}]}
            elif "先沿管道找连接点" in prompt:
                assert "CI-06/6.11" in prompt
                body = {"findings": []}
            else:
                body = {"findings": []}
            return LLMResult(json.dumps(body), "stub", 1)

    monkeypatch.setattr("chem_inspect.pipeline.verify_bbox", lambda *args, **kwargs:
                        VerifyResult(confirmed=False, confidence=0.9, reason="头部不够清晰"))
    outcomes = judge_frame_multi(
        _image_bytes(), frame_ref=_ref(), point=None, client=Client(),
        rules=RULES, taxonomy=TAXONOMY, store=LocalBlobStore(tmp_path),
        model="stub", verify_model="verify", check_items=PILOT, trace_sink=trace,
        catalog=catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml")),
    )
    assert sorted(set(checked_groups)) == ["CI-02", "CI-06"]
    assert len(outcomes) == 1
    assert outcomes[0].event.verdict.is_hazard
    assert outcomes[0].event.verdict.need_manual_review
    assert "复核结论不一致" in outcomes[0].event.verdict.reason
    assert 100 < outcomes[0].event.detections[0].bbox[0] < 200
    assert sum(step["step"] == "region_inspection" for step in trace) == 2


def test_catalog_uses_overlapping_original_tiles_when_localization_fails(tmp_path):
    from chem_inspect.catalog import catalog_specs
    from chem_inspect.imaging import load_image
    from chem_inspect.llm.base import LLMResult

    image = BytesIO()
    Image.new("RGB", (2400, 1800)).save(image, format="JPEG")
    trace = []

    class Client(MockClient):
        def chat_vision(self, image, prompt, **kwargs):
            if '"groups"' in prompt:
                return LLMResult("invalid scan output", "stub", 1)
            if "此局部图" in prompt:
                assert load_image(image).width == 1280
            return LLMResult('{"findings":[]}', "stub", 1)

    outcomes = judge_frame_multi(
        image.getvalue(), frame_ref=_ref(), point=None, client=Client(),
        rules=RULES, taxonomy=TAXONOMY, store=LocalBlobStore(tmp_path),
        model="stub", trace_sink=trace, catalog=catalog_specs(Path("产品代码/数据与知识/config/sub_items_catalog.yaml")),
    )
    assert len(outcomes) == 1 and not outcomes[0].ok
    assert outcomes[0].event.verdict.inspection.origin == "catalog_incomplete"
    assert any(step["step"] == "open_inspection" and step["ok"] for step in trace)
    regions = {step["region"] for step in trace if step["step"] == "region_inspection"}
    assert regions == {
        (0, 0, 1320, 990), (1080, 0, 2400, 990),
        (0, 810, 1320, 1800), (1080, 810, 2400, 1800),
    }
