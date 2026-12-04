from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from threading import Barrier

from fastapi.testclient import TestClient
from PIL import Image

from chem_inspect.api.app import create_app
from chem_inspect.catalog import catalog_specs
from chem_inspect.contracts import (
    Detection,
    EngineInfo,
    FrameRef,
    HazardEvent,
    InspectionFinding,
    Verdict,
)
from chem_inspect.db import reset_db
from chem_inspect.llm.base import LLMResult
from chem_inspect.pipeline import JudgeOutcome, judge_frame_multi
from chem_inspect.rules import RuleSet
from chem_inspect.settings import Settings
from chem_inspect.storage import LocalBlobStore
from chem_inspect.verify import VerifyResult
from chem_inspect.worker import FrameWorker

CONFIG = Path("产品代码/数据与知识/config")
RULES = RuleSet.from_yaml(CONFIG / "hazard_rules.yaml")
DIMENSIONS = {
    "people": {"status": "visible", "observation": "能见人员"},
    "equipment": {"status": "visible", "observation": "能见设备"},
    "materials": {"status": "not_visible"},
    "environment": {"status": "visible"},
}


def photo():
    buffer = BytesIO()
    Image.effect_noise((800, 600), 45).convert("RGB").save(buffer, "JPEG")
    return buffer.getvalue()


def run_photo(tmp_path, client, catalog, **kwargs):
    return judge_frame_multi(
        photo(), frame_ref=FrameRef(task_id="test", point_id="GENERAL", frame_uri="test.jpg",
                                   captured_at=datetime.now(UTC)),
        client=client, rules=RULES, taxonomy={}, store=LocalBlobStore(tmp_path),
        model="stub", catalog=catalog, **kwargs,
    )


def test_every_matched_item_is_accounted_for_and_open_groups_are_reconciled(tmp_path, monkeypatch):
    # A 13-item group forces more than one batch. Another group is discovered in open inspection.
    source = catalog_specs(CONFIG / "sub_items_catalog.yaml")
    parent = next(spec for spec in source if spec.item_code == "CI-06")
    second = next(spec for spec in source if spec.item_code == "CI-02")
    catalog = tuple(replace(parent, sub_code=f"6.{i}") for i in range(1, 14)) + (second,)
    pending_code = "CI-06/6.13"
    checked_calls = []
    verified = []
    trace = []

    class Client:
        def chat_vision(self, image, prompt, **kwargs):
            if '"dimensions"' in prompt or '"groups"' in prompt:
                if '"dimensions"' in prompt:
                    assert "人、机、料、环" in prompt and "CI-06" not in prompt
                else:
                    assert "CI-06" in prompt and "大项导航" in prompt
                body = {
                    "groups": ["CI-06"], "dimensions": DIMENSIONS,
                    "focus_regions": [{"bbox": [350, 300, 650, 650], "reason": "居中正对"}],
                }
            elif '"judgments"' in prompt:
                criteria, _ = json.JSONDecoder().raw_decode(prompt.split("待筛查编号及判据：", 1)[1])
                keys = list(criteria)
                checked_calls.append(keys)
                if keys == [pending_code] and checked_calls.count([pending_code]) == 1:
                    body = {"judgments": [], "absent": [pending_code, pending_code]}
                elif keys == [pending_code]:
                    body = {"judgments": [], "not_applicable": keys}
                else:
                    hits = [{"code": "CI-06/6.1", "title": "中央连接处螺母缺失", "present": True,
                             "confidence": .82, "evidence": "中央连接处的一个螺柱上未见螺母",
                             "bbox": [420, 390, 570, 570]}] if "CI-06/6.1" in keys else []
                    body = {"judgments": hits,
                            "absent": [code for code in keys if code != "CI-06/6.1"]}
            elif prompt.startswith("只检查"):
                body = {"findings": []}
            else:
                assert '"findings"' in prompt
                body = {"findings": [
                    {"title": "右侧设施固定件缺失", "confidence": .8, "evidence": "右侧设施底座有空孔",
                     "bbox": [675, 325, 825, 480], "group": "CI-02", "safety_facility": True},
                    {"title": "左边临时防护部件开裂", "confidence": .76, "evidence": "左边临时防护部件有贯通裂纹",
                     "bbox": [90, 420, 210, 570], "severe": True},
                ]}
            return LLMResult(json.dumps(body), "stub", 2)

    def verify(*args, **kwargs):
        verified.append(args[1])
        return VerifyResult(confirmed=False, confidence=.5, reason="细查未确认")

    monkeypatch.setattr("chem_inspect.pipeline.verify_bbox", verify)
    outcomes = run_photo(tmp_path, Client(), catalog, trace_sink=trace, verify_model="verify")
    phases = [row["step"] for row in trace]
    assert phases.index("dimension_scan") < phases.index("catalog_group_match") < phases.index("catalog_candidates")
    assert max(i for i, step in enumerate(phases) if step == "verify") < phases.index("catalog_coverage")
    coverage = next(row for row in trace if row["step"] == "catalog_coverage")
    assert coverage["ok"] and coverage["checked"] == coverage["expected"] == 14
    assert coverage["statuses"][pending_code] == "not_applicable"
    assert checked_calls.count([pending_code]) == 2
    assert any(row["step"] == "catalog_discovered_groups" and row["groups"] == ["CI-02"]
               for row in trace)
    assert sorted(o.event.verdict.inspection.origin for o in outcomes) == [
        "catalog_match", "group_without_subitem", "outside_catalog",
    ]
    verdict = outcomes[0].event.verdict
    assert verdict.check_item_code == "CI-06" and verdict.sub_item_code == "6.1"
    assert verdict.inspection.title == "中央连接处螺母缺失" and verdict.inspection.focus
    assert len(verified) == 3
    assert all(o.event.verdict.evidence_crop_uri and "复核结论不一致" in o.event.verdict.reason
               for o in outcomes)


def test_unchecked_catalog_items_and_unseen_conditions_do_not_turn_into_clear(tmp_path):
    catalog = tuple(spec for spec in catalog_specs(CONFIG / "sub_items_catalog.yaml")
                    if spec.item_code == "CI-02")[:2]
    trace = []
    requested = []

    class Client:
        def chat_vision(self, image, prompt, **kwargs):
            if '"dimensions"' in prompt or '"groups"' in prompt:
                body = {"groups": ["CI-02"], "dimensions": DIMENSIONS}
            elif '"judgments"' in prompt:
                criteria, _ = json.JSONDecoder().raw_decode(prompt.split("待筛查编号及判据：", 1)[1])
                requested.append(list(criteria))
                body = {"judgments": [], "not_applicable": list(criteria)[:1] if len(criteria) > 1 else []}
            elif prompt.startswith("只检查"):
                body = {"findings": []}
            else:
                body = {"findings": [{"title": "壳体支撑开裂", "group": "CI-02", "confidence": .8,
                                      "evidence": "右侧壳体支撑表面有明显裂纹"}],
                        "limitation": "内部动作状态照片中不可见"}
            return LLMResult(json.dumps(body), "stub", 2)

    outcomes = run_photo(tmp_path, Client(), catalog, trace_sink=trace)
    assert requested == [[f"CI-02/{spec.sub_code}" for spec in catalog], [f"CI-02/{catalog[1].sub_code}"]]
    by_origin = {o.event.verdict.inspection.origin: o for o in outcomes}
    assert set(by_origin) == {"catalog_incomplete", "catalog_unresolved", "insufficient_evidence"}
    assert not by_origin["catalog_incomplete"].ok
    unresolved = by_origin["catalog_unresolved"].event.verdict
    assert unresolved.is_hazard and unresolved.need_manual_review and unresolved.check_item_code == "CI-02"
    assert by_origin["insufficient_evidence"].event.verdict.need_manual_review


def test_public_cap_stable_and_admin_can_review_hidden_findings(tmp_path, monkeypatch):
    def fake_judge(data, *, frame_ref, **kwargs):
        flags = {
            "A": (True, True, True), "B": (True, True, False), "C": (True, False, False),
            "D": (False, True, True), "E": (False, True, True), "F": (False, True, True),
            "G": (False, False, True), "H": (False, False, False), "缺证据": (True, True, True),
        }
        output = []
        for title, (severe, safety, focus) in reversed(list(flags.items())):
            finding = InspectionFinding(
                origin="catalog_match", route="catalog", title=title,
                evidence="" if title == "缺证据" else f"{title}号设备右侧固定件脱落",
                severe=severe, safety_facility=safety, focus=focus,
            )
            x = 40 * (ord(title) - 64) if title.isascii() else 60
            output.append(JudgeOutcome(HazardEvent(
                frame_ref=frame_ref,
                engine=EngineInfo(model_id="stub", prompt_version="test", rule_version="0.1.0"),
                detections=[Detection(hazard_type="CI-01/1.1", score=.9, bbox=[x, 10, x + 20, 100])],
                verdict=Verdict(
                    is_hazard=True, hazard_type="CI-01/1.1", confidence=.9,
                    reason="旧目录说明", check_item_code="CI-01", sub_item_code="1.1",
                    check_item_name="多个可能情形", inspection=finding,
                    evidence_crop_uri=frame_ref.frame_uri,
                ),
            )))
        return output

    monkeypatch.setattr("chem_inspect.worker.judge_frame_multi", fake_judge)
    monkeypatch.setattr("chem_inspect.api.diagnostics.local_desktop", lambda request: True)
    reset_db()
    settings = Settings(_env_file=None, data_dir=tmp_path / "app", config_dir=CONFIG, worker_enabled=False)
    try:
        with TestClient(create_app(settings)) as client:
            sent = client.post("/api/v1/conversations/send",
                               data={"point_id": "GENERAL", "model": "stub"},
                               files={"files": ("test.jpg", photo(), "image/jpeg")})
            assert sent.status_code == 200
            turn = sent.json()
            frame_id = turn["message"]["task"]["frames"][0]["frame_id"]
            worker = FrameWorker(client.app.state.ctx)
            try:
                worker.process_frame(frame_id)
            finally:
                worker.stop()
            url = f'/api/v1/conversations/{turn["id"]}'
            public = client.get(url).json()["messages"][0]["task"]["frames"][0]
            assert [row["check_item_name"] for row in public["events"]] == list("ABCDE")
            assert public["event"] == public["events"][0]
            assert all(row["evidence_url"] and "右侧固定件脱落" in row["reason"]
                       and "inspection" not in row and "confidence" not in row for row in public["events"])
            listed = client.get("/api/v1/events?limit=3&offset=2").json()["items"]
            assert len(listed) == 3 and {row["check_item_name"] for row in listed} <= set("ABCDE")
            assert client.post("/api/v1/diagnostics/login",
                               headers={"X-ChemInspect-Desktop": "1"}).status_code == 200
            trail = client.get(f"/api/v1/frames/{frame_id}/trace").json()["trace"]
            selection = next(step for step in trail if step["step"] == "public_selection")
            assert selection["hazards"] == 9
            assert selection["selected"] == [row["event_id"] for row in public["events"]]
            admin = client.get(url).json()["messages"][0]["task"]["frames"][0]["events"]
            assert len(admin) == 9
            hidden = next(row for row in admin if row["inspection"]["title"] == "F")
            event_id = hidden["event_id"]
            assert client.post(f"/api/v1/events/{event_id}/review",
                               json={"event_id": event_id, "action": "confirm", "reviewer": "expert"}).status_code == 200
            assert client.get(f"/api/v1/events/{event_id}").json()["reviews"][0]["action"] == "confirm"
            assert client.post("/api/v1/diagnostics/lock").status_code == 200
            assert client.get(f"/api/v1/events/{event_id}").status_code == 404
    finally:
        reset_db()


def test_five_routes_start_together_and_keep_a_fixed_item_scope(tmp_path):
    target = next(spec for spec in catalog_specs(CONFIG / "sub_items_catalog.yaml")
                  if spec.item_code == "CI-06")
    barrier = Barrier(2, timeout=3)
    trace = []
    code = f"{target.item_code}/{target.sub_code}"

    class Client:
        def chat_vision(self, image, prompt, **kwargs):
            if '"dimensions"' in prompt or prompt.startswith("独立检查整张输入图"):
                barrier.wait()
            if '"dimensions"' in prompt or '"groups"' in prompt:
                body = {"groups": [], "dimensions": DIMENSIONS}
            elif '"judgments"' in prompt:
                body = {"judgments": [], "absent": [code]}
            elif prompt.startswith("独立检查整张输入图"):
                body = {"findings": [{
                    "title": "范围外", "evidence": "地面积液",
                    "confidence": .9, "group": "CI-02", "code": "CI-02/2.1",
                }]}
            else:
                body = {"findings": []}
            return LLMResult(json.dumps(body), "stub", 2)

    outcomes = run_photo(tmp_path, Client(), (target,), scoped_codes=True, trace_sink=trace)
    dispatch = next(row for row in trace if row["step"] == "five_way_dispatch")
    assert dispatch["routes"] == ["people", "equipment", "materials", "environment", "open"]
    assert all(row["ok"] for row in trace if row["step"] in {"catalog", "open_inspection"})
    coverage = next(row for row in trace if row["step"] == "catalog_coverage")
    assert coverage["statuses"] == {code: "absent"}
    assert all(not outcome.event.verdict.is_hazard for outcome in outcomes)


def test_readable_meter_is_cropped_and_checked_before_branch_completes(tmp_path):
    spec = next(item for item in catalog_specs(CONFIG / "sub_items_catalog.yaml")
                if item.sub_code == "17.5")
    trace = []

    class Client:
        def chat_vision(self, image, prompt, **kwargs):
            if kwargs.get("model") == "ocr-stub":
                with Image.open(BytesIO(image)) as crop:
                    assert crop.width < 800 and crop.height < 600
                body = {"value": 2.5, "unit": "MPa", "confidence": .98,
                        "scale_min": 0, "scale_max": 3}
            elif '"dimensions"' in prompt or '"groups"' in prompt:
                body = {"groups": ["CI-17"], "dimensions": DIMENSIONS}
            elif '"judgments"' in prompt:
                assert "独立读表" in prompt
                checks, _ = json.JSONDecoder().raw_decode(prompt.split("子项查验要求：", 1)[1])
                assert checks["CI-17/17.5"]["OCR量程"]["normal_fraction"] == [1 / 3, 2 / 3]
                assert checks["CI-17/17.5"]["裁切复核"] is False
                body = {"judgments": [{"code": "CI-17/17.5", "present": False,
                                       "confidence": .95, "bbox": [350, 300, 550, 550]}]}
            else:
                body = {"findings": []}
            return LLMResult(json.dumps(body), kwargs.get("model") or "stub", 1)

    outcomes = run_photo(tmp_path, Client(), (spec,), ocr_model="ocr-stub", trace_sink=trace)
    finding = next(result.event.verdict for result in outcomes if result.event.verdict.is_hazard)
    assert finding.sub_item_code == "17.5" and "2.5MPa" in finding.reason
    meter_index = next(i for i, step in enumerate(trace) if step["step"] == "meter")
    done_index = next(i for i, step in enumerate(trace)
                      if step["step"] == "lane_check_done" and step["lane"] == "equipment")
    assert meter_index < done_index
    assert trace[meter_index]["lane"] == "equipment"
    assert trace[meter_index]["evidence_url"].endswith("_meter.jpg")
