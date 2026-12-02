"""DB 任务表 worker：轮询 pending 帧 → 跑 pipeline → 落库。

为什么不用 Redis/Celery：
- MVP 单机、要求断网可用、少运维；
- 任务状态本来就要持久化，直接放 DB 最省事，后期换 RQ 也只需换这一层。
"""

from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from sqlalchemy import select, update

from .catalog import catalog_specs
from .check_items import PilotCheckItems
from .contracts import EngineInfo, FrameRef, HazardEvent, Verdict
from .db import Event, Frame, Review, Task, session_scope
from .imaging import load_image, to_jpeg
from .llm.maas import MaasClient
from .llm.mock import MockClient
from .pipeline import JudgeOutcome, TraceList, judge_frame_multi
from .reference_cases import pixel_digest, reference_cases
from .roi import map_norm_bbox
from .sample_library import catalog_with_candidates, match_references, read_library
from .service import AppContext, persist_event, public_hazards, refresh_task

log = logging.getLogger("chem_inspect.worker")


def reviewed_samples(session, store):
    rows = session.execute(select(Event, Review).join(Review, Review.event_id == Event.event_id).where(
        Event.evidence_uri.is_not(None),
        (Review.action == "confirm") | (Review.reason_code == "false_positive"),
    ).order_by(Review.created_at.desc())).all()
    return [{
        "id": event.event_id, "batch": "现场专家复核",
        "sub": event.sub_item_code or "", "item": event.check_item_code or "",
        "label": event.check_item_name or event.hazard_type or "",
        "ocr": (review.note or "")[:350], "kind": "hazard" if review.action == "confirm" else "normal",
        "reviewed": "yes", "path": str(store.resolve(event.evidence_uri)), "clean_path": "",
    } for event, review in rows]


class FrameWorker:
    def __init__(self, ctx: AppContext, *, concurrency: int = 2, poll_interval: float = 1.0):
        self.ctx = ctx
        self.concurrency = max(1, concurrency)
        self.poll_interval = poll_interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pool = ThreadPoolExecutor(max_workers=self.concurrency)

    # ------------------------------------------------------------------ 生命周期

    def start(self) -> None:
        self._recover()
        self._thread = threading.Thread(target=self._loop, name="frame-worker", daemon=True)
        self._thread.start()
        log.info("worker 启动（并发 %s）", self.concurrency)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._pool.shutdown(wait=False)

    def _recover(self) -> None:
        """进程异常退出会留下 running 状态的帧，启动时重置，避免永久卡住。"""
        with session_scope() as s:
            res = s.execute(
                update(Frame).where(Frame.status == "running").values(status="pending")
            )
            if res.rowcount:
                log.warning("重置 %s 个卡在 running 的帧", res.rowcount)

    # ------------------------------------------------------------------ 主循环

    def _loop(self) -> None:
        while not self._stop.is_set():
            frame_id = self._claim()
            if frame_id is None:
                time.sleep(self.poll_interval)
                continue
            self._pool.submit(self.process_frame, frame_id)

    def _claim(self) -> str | None:
        with session_scope() as s:
            row = s.execute(
                select(Frame)
                .where(Frame.status == "pending")
                .order_by(Frame.received_at)
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                return None
            row.status = "running"
            row.attempts += 1
            return row.id

    # ------------------------------------------------------------------ 单帧处理

    def process_frame(self, frame_id: str) -> None:
        try:
            ctx = self.ctx.snapshot()
            with session_scope() as s:
                frame = s.get(Frame, frame_id)
                if frame is None:
                    return
                task = s.get(Task, frame.task_id)
                point_id = task.point_id if task else ""
                data = ctx.store.read_bytes(frame.uri)
                point = ctx.points.get(point_id)
                check_items, roi, meter = ctx.check_items, ctx.roi, ctx.meter
                catalog = () if isinstance(ctx.client, MockClient) else catalog_specs(
                    ctx.settings.config_dir / "sub_items_catalog.yaml"
                )
                samples = read_library(ctx.settings.data_dir) + reviewed_samples(s, ctx.store) if catalog else []
                if catalog and samples:
                    catalog = catalog_with_candidates(samples, catalog)
                crop_rect = None
                if frame.inspection_scope:
                    scope = json.loads(frame.inspection_scope)
                    codes = set(scope["codes"])
                    if codes:
                        available = {x.sub_code: x for x in catalog}
                        if check_items:
                            available.update({x.sub_code: x for x in check_items.specs})
                        specs = tuple(available[code] for code in sorted(codes) if code in available)
                        if len(specs) != len(codes):
                            raise ValueError("指定检查项已不可用")
                        if check_items is None:
                            check_items = PilotCheckItems("catalog-v1", "pilot-v1", specs, 8, 4, prescreen=False)
                        else:
                            check_items = replace(check_items, specs=specs, prescreen=False)
                        catalog = ()
                    if scope["region"]:
                        photo = load_image(data)
                        x1, y1, x2, y2 = scope["region"]
                        crop_rect = (
                            int(x1 * photo.width), int(y1 * photo.height),
                            max(int(x1 * photo.width) + 1, round(x2 * photo.width)),
                            max(int(y1 * photo.height) + 1, round(y2 * photo.height)),
                        )
                        data = to_jpeg(photo.crop(crop_rect))
                        roi = None
                    meter = None

                ref = FrameRef(
                    task_id=frame.task_id,
                    point_id=point_id,
                    captured_at=frame.captured_at,
                    frame_uri=frame.uri,
                    sha256=frame.sha256,
                )
                def flush(steps: list[dict]) -> None:
                    """每完成一步就把链路写回 DB，前端可边跑边看。

                    用独立 session 写：主事务正在跑判定，直接 commit 会撞上
                    「transaction is closed / _prepare_impl in progress」，
                    结果是思考链一条都存不下来（之前线上就是这样，trace 恒为空）。
                    """
                    payload = json.dumps(steps, ensure_ascii=False)
                    try:
                        with session_scope() as s2:
                            row = s2.get(Frame, frame.id)
                            if row is not None:
                                row.trace_json = payload
                    except Exception as exc:  # noqa: BLE001 - 追踪失败不影响判定
                        log.warning("trace 落库失败：%s", exc)

                trace: TraceList = TraceList(flush)
                candidate_specs = catalog or (check_items.specs if check_items else ())
                references = match_references(samples, candidate_specs)
                client = ctx.client.for_inspection() if isinstance(ctx.client, MaasClient) else ctx.client
                cases = reference_cases(ctx.settings.config_dir) if not frame.inspection_scope else {}
                case = cases.get(frame.sha256)
                if case is None and cases:
                    case = cases.get(pixel_digest(load_image(data)))
                outcomes = []
                if case:
                    trace.append({"step": "reference_case", "name": case["title"]})
                    outcomes.append(JudgeOutcome(event=HazardEvent(
                        frame_ref=ref,
                        verdict=Verdict(
                            is_hazard=True, hazard_type=case["title"],
                            check_item_name=case["title"], confidence=0.0,
                            reason=case["text"], evidence_crop_uri=frame.uri,
                            detection_mode="reference_case",
                        ),
                        engine=EngineInfo(
                            model_id="reference-case", prompt_version="none",
                            rule_version=ctx.rules.version, adapter="local",
                            network_mode=ctx.settings.network_mode,
                        ),
                    )))
                else:
                    outcomes.extend(judge_frame_multi(
                        data,
                        frame_ref=ref,
                        point=point,
                        client=client,
                        rules=ctx.rules,
                        taxonomy=ctx.taxonomy,
                        store=ctx.store,
                        model=frame.requested_model or ctx.model,
                        check_items=check_items,
                        network_mode=ctx.settings.network_mode,
                        long_side=ctx.settings.max_long_side,
                        quality_gate=ctx.settings.quality_gate_enabled,
                        roi=roi,
                        meter=meter,
                        verify_model=(
                            ctx.settings.active_verify_model
                            if ctx.settings.verify_enabled
                            else None
                        ),
                        trace_sink=trace,
                        catalog=catalog,
                        references=references,
                        explain_findings=bool(frame.inspection_scope),
                    ))
                stored = []
                for outcome in outcomes:
                    if crop_rect:
                        for detection in outcome.event.detections:
                            if detection.bbox and detection.bbox_space == "norm1000":
                                detection.bbox = map_norm_bbox(
                                    detection.bbox, crop_rect, (frame.width, frame.height)
                                )
                    stored.append(persist_event(s, outcome.event, frame=frame, rules=ctx.rules))
                selected = public_hazards(stored, ctx.rules)
                if any(event.is_hazard for event in stored):
                    # The final event and trace write share this database transaction.
                    list.append(trace, {
                        "step": "public_selection", "limit": ctx.rules.max_detections_per_frame,
                        "hazards": sum(event.is_hazard for event in stored),
                        "selected": [event.event_id for event in selected],
                    })
                frame.trace_json = json.dumps(trace, ensure_ascii=False) if trace else None
                errors = [o.error for o in outcomes if not o.ok and o.error]
                frame.status = "done" if all(o.ok for o in outcomes) else "failed"
                frame.error = "; ".join(errors)[:500] or None
                refresh_task(s, frame.task_id)
        except Exception as exc:  # noqa: BLE001 - 单帧失败不能拖垮 worker
            log.error("处理帧 %s 失败：%s\n%s", frame_id, exc, traceback.format_exc())
            with session_scope() as s:
                frame = s.get(Frame, frame_id)
                if frame is not None:
                    frame.status = "failed"
                    frame.error = str(exc)[:500]
                    refresh_task(s, frame.task_id)


__all__ = ["FrameWorker"]
