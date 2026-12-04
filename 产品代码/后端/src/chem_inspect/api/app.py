"""FastAPI 应用（MVP 单机）。

职责边界：本层只做「收下 → 落盘 → 入队 → 查询」，识别全部交给 worker/pipeline。
这样后期搬阿里云 FC 时，handler 与 pipeline 都不用改。
"""

from __future__ import annotations

import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import datetime
from itertools import count
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select

from ..contracts import ReviewAction
from ..db import Event, Frame, Review, Task, init_db, session_scope
from ..imaging import load_image
from ..service import (
    AppContext,
    build_context,
    export_rows,
    inspection_details,
    public_event_reason,
    public_hazards,
    rank_hazards,
    refresh_task,
    stats,
)
from ..settings import Settings, get_settings
from ..storage import sha256_bytes
from ..worker import FrameWorker
from .detect import register_detect_routes
from .diagnostics import DiagnosticsAccess, read_trace

log = logging.getLogger("chem_inspect.api")


class TaskCreate(BaseModel):
    route_id: str | None = None
    source: str = "image"
    robot_id: str = "manual"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(sep=" ") if value else None


def _web(ctx: AppContext, uri: str | None) -> str | None:
    if not uri:
        return None
    try:
        return ctx.store.web_path(uri)
    except ValueError:
        return None


def _hazard_conclusion(e: Event, ctx: AppContext) -> str:
    if e.detection_mode == "reference_case":
        return e.reason.strip() or "照片中发现疑似隐患。"

    inspection = inspection_details(e)
    title = inspection.title.strip() if inspection else ""
    if not title and not e.check_item_code:
        title = (e.check_item_name or "").strip()
    title = re.split(r"[。！？；;\n]", title, maxsplit=1)[0].strip()
    raw_name = (e.check_item_name or "").split("/")[-1].strip(" 。；;")
    if (title or raw_name) == "变送器外壳表面存在污渍":
        return "变送器外壳可见污迹。"

    spec = next((
        row for row in ctx.catalog
        if e.check_item_code == row.item_code and e.sub_item_code == row.sub_code
    ), None) if e.check_item_code else None

    def normalize(value: str) -> str:
        return re.sub(r"[\W_]+", "", value)

    catalog_text = (spec.sub_name, spec.criteria) if spec else ()
    original_names = (e.check_item_name or "", *(e.check_item_name or "").split("/")[1:], *catalog_text)
    copied = (spec or e.check_item_code) and any(
        normalize(title) == normalize(name) for name in original_names
    )
    if not title or copied or len(title) > 40 or title.startswith(("位于画面", "图中", "画面中")):
        return "照片中发现疑似隐患。"
    return title.rstrip("，、：: ") + "。"


def event_dict(e: Event, ctx: AppContext, *, admin: bool = False) -> dict[str, Any]:
    inspection = inspection_details(e)
    data = {
        "event_id": e.event_id,
        "task_id": e.task_id,
        "hazard_type": e.hazard_type,
        "check_item_code": e.check_item_code,
        "sub_item_code": e.sub_item_code,
        "check_item_name": e.check_item_name,
        "detection_mode": e.detection_mode,
        "is_hazard": e.is_hazard,
        "source": "reference_case" if e.detection_mode == "reference_case" else "inspection",
        "level": e.level,
        "confidence": round(e.confidence, 3),
        "reason": public_event_reason(e.reason),
        "sop_ref": e.sop_ref,
        "sop_pending": e.sop_ref is None,
        "action": e.action,
        "status": e.status,
        "need_manual_review": e.need_manual_review,
        "degraded": e.degraded,
        "duplicate_of": e.duplicate_of,
        "evidence_url": _web(ctx, e.evidence_uri),
        "detections": json.loads(e.bbox_json or "[]"),
        "engine": {
            "model_id": e.model_id,
            "prompt_version": e.prompt_version,
            "rule_version": e.rule_version,
        },
        "created_at": _iso(e.created_at),
    }

    if admin:
        if inspection:
            data["inspection"] = inspection.model_dump()
    else:
        for key in ("level", "confidence", "sop_ref", "sop_pending", "action", "detections",
                    "engine", "detection_mode", "duplicate_of"):
            data.pop(key)
        reason = data["reason"]
        for prefix in ("[判据条款待专家确认] ", "[不可判定] "):
            reason = reason.removeprefix(prefix)
        if reason.startswith(("[低置信未发现", "[置信度低于阈值")):
            reason = "图中证据不足，暂无法确认该问题。"
        reason = reason.split("；二次确认通过（", 1)[0].split("；复核意见：", 1)[0]
        if e.is_hazard and inspection and inspection.evidence:
            data["check_item_name"] = inspection.title or data["check_item_name"]
            reason = public_event_reason(inspection.evidence)
        if e.is_hazard and inspection and (not inspection.evidence.strip() or not e.evidence_uri):
            data.update(is_hazard=False, hazard_type=None, check_item_name="待核实", need_manual_review=True)
            reason = "照片中的可见证据不足，请核实。"
        data["reason"] = reason
        data["conclusion"] = (
            _hazard_conclusion(e, ctx) if data["is_hazard"]
            else "照片中的情况暂无法确认。" if e.need_manual_review or e.degraded
            else "本次检查范围内未发现明显隐患。"
        )
    return data


def task_dict(t: Task) -> dict[str, Any]:
    return {
        "task_id": t.id,
        "route_id": t.route_id,
        "robot_id": t.robot_id,
        "source": t.source,
        "status": t.status,
        "total_frames": t.total_frames,
        "done_frames": t.done_frames,
        "created_at": _iso(t.created_at),
        "finished_at": _iso(t.finished_at),
    }


def frame_dict(f: Frame, events: list[Event], ctx: AppContext, *, admin: bool = False) -> dict[str, Any]:
    if admin:
        events = rank_hazards(events) + [event for event in events if not event.is_hazard]
    else:
        hazards = public_hazards(events, ctx.rules)
        notices = [e for e in events if not e.is_hazard]
        if not hazards:
            unverified = next((e for e in events if e.is_hazard), None)
            if unverified is not None:
                notices.insert(0, unverified)
        events = hazards + notices
    rendered = [event_dict(event, ctx, admin=admin) for event in events]
    primary = next((event for event in rendered if event["is_hazard"]), rendered[0] if rendered else None)
    return {
        "frame_id": f.id,
        "model": f.requested_model if admin else None,
        "region": json.loads(f.inspection_scope)["region"] if f.inspection_scope else None,
        "status": f.status,
        "error": "巡检未能完整执行，请人工核实" if f.error else None,
        "url": _web(ctx, f.uri),
        "width": f.width,
        "height": f.height,
        "captured_at": _iso(f.captured_at),
        "event": primary,
        "events": rendered,
    }


def task_detail(s, task_id: str, ctx: AppContext, *, admin: bool = False) -> dict[str, Any]:
    task = s.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    frames = (
        s.execute(
            select(Frame).where(Frame.task_id == task_id).order_by(Frame.received_at)
        )
        .scalars()
        .all()
    )
    events = s.execute(select(Event).where(Event.task_id == task_id)).scalars().all()
    by_frame: dict[str, list[Event]] = {}
    for event in events:
        by_frame.setdefault(event.frame_id, []).append(event)
    return {
        **task_dict(task),
        "frames": [frame_dict(f, by_frame.get(f.id, []), ctx, admin=admin) for f in frames],
    }


def public_event_page(s, stmt, ctx: AppContext, limit: int, offset: int) -> list[Event]:
    """Apply the single-frame visibility rule before paginating the public board."""
    result = []
    visible: dict[str, set[str]] = {}
    size = max(100, limit)
    for start in count(0, size):
        page = s.scalars(stmt.limit(size).offset(start)).all()
        if not page:
            break
        new_frames = {event.frame_id for event in page if event.is_hazard} - visible.keys()
        if new_frames:
            by_frame: dict[str, list[Event]] = {frame_id: [] for frame_id in new_frames}
            for event in s.scalars(select(Event).where(
                Event.frame_id.in_(new_frames), Event.is_hazard.is_(True)
            )):
                by_frame[event.frame_id].append(event)
            visible.update({
                frame_id: {event.event_id for event in public_hazards(events, ctx.rules)}
                for frame_id, events in by_frame.items()
            })
        for event in page:
            if event.is_hazard and event.event_id not in visible[event.frame_id]:
                continue
            if offset:
                offset -= 1
                continue
            result.append(event)
            if len(result) == limit:
                return result
        if len(page) < size:
            break
    return result


def create_app(settings: Settings | None = None) -> FastAPI:
    st = settings or get_settings()
    (st.data_dir / "blobs").mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(st.data_dir / "app.db")
        ctx = build_context(st)
        app.state.ctx = ctx
        app.state.worker = None
        if st.worker_enabled:
            worker = FrameWorker(
                ctx,
                concurrency=st.worker_concurrency,
                poll_interval=st.worker_poll_interval,
            )
            worker.start()
            app.state.worker = worker
        log.info(
            "API 启动：model=%s network=%s client=%s",
            ctx.model,
            st.network_mode.value,
            type(ctx.client).__name__,
        )
        try:
            yield
        finally:
            if app.state.worker:
                app.state.worker.stop()

    app = FastAPI(title="化工巡检 · 隐患识别 Agent", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.mount("/files", StaticFiles(directory=str(st.data_dir / "blobs")), name="files")

    @app.middleware("http")
    async def prevent_diagnostics_caching(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith((
            "/api/v1/events", "/api/v1/tasks", "/api/v1/conversations", "/api/v1/export",
        )):
            response.headers["Cache-Control"] = "no-store"
        return response

    def ctx_of(request: Request) -> AppContext:
        return request.app.state.ctx.snapshot()

    # 玄创平台第三方算法协议（POST /detect_single），与内部 45 项接口并存
    register_detect_routes(app)
    from .conversation import register_conversations

    diagnostics = DiagnosticsAccess(st.data_dir / "diagnostics-password")
    register_conversations(app, task_detail, diagnostics.allowed)
    from .runtime import register_runtime_routes
    register_runtime_routes(app)
    diagnostics.register(app)

    # ---------------------------------------------------------------- 基础

    @app.get("/api/v1/health")
    def health(request: Request) -> dict[str, Any]:
        ctx = ctx_of(request)
        return {
            "status": "ok",
            "network_mode": ctx.settings.network_mode.value,
            "model": ctx.model,
            "client": type(ctx.client).__name__,
            "mock": type(ctx.client).__name__ == "MockClient",
            "rules_version": ctx.rules.version,
            "check_items_count": len(ctx.catalog),
            "quality_gate": ctx.settings.quality_gate_enabled,
            "verify": {
                "enabled": ctx.settings.verify_enabled,
                "model": ctx.settings.verify_model if ctx.settings.verify_enabled else None,
            },
            "max_long_side": ctx.settings.max_long_side,
        }

    @app.get("/api/v1/config")
    def config(request: Request) -> dict[str, Any]:
        ctx = ctx_of(request)
        return {
            "categories": [
                {
                    "id": c["id"],
                    "name": c["name"],
                    "in_mvp": bool(c.get("in_mvp")),
                    "vision_detectable": c.get("vision_detectable"),
                    "level": ctx.rules.level_for(c["id"]),
                }
                for c in ctx.taxonomy["categories"]
            ],
            "thresholds": {
                "conf_drop": ctx.rules.conf_drop,
                "conf_review": ctx.rules.conf_review,
            },
            "criteria_confirmed": bool(ctx.taxonomy.get("criteria_confirmed", False)),
            "check_items": {"items": [
                {"code": code, "name": name}
                for code, name in dict((spec.item_code, spec.item_name) for spec in ctx.catalog).items()
            ]},
        }

    # ---------------------------------------------------------------- 任务

    @app.post("/api/v1/tasks", status_code=201)
    def create_task(body: TaskCreate) -> dict[str, Any]:
        with session_scope() as s:
            task = Task(
                point_id="",
                route_id=body.route_id,
                robot_id=body.robot_id,
                source=body.source,
            )
            s.add(task)
            s.flush()
            return task_dict(task)

    @app.get("/api/v1/tasks")
    def list_tasks(limit: int = Query(20, ge=1, le=200)) -> list[dict[str, Any]]:
        with session_scope() as s:
            rows = s.execute(
                select(Task).order_by(Task.created_at.desc()).limit(limit)
            ).scalars()
            return [task_dict(t) for t in rows]

    @app.get("/api/v1/tasks/{task_id}")
    def get_task(task_id: str, request: Request) -> dict[str, Any]:
        ctx = ctx_of(request)
        with session_scope() as s:
            return task_detail(s, task_id, ctx, admin=diagnostics.allowed(request))

    # ---------------------------------------------------------------- 运行链路

    @app.get("/api/v1/frames/{frame_id}/trace")
    def get_frame_trace(frame_id: str, request: Request, response: Response) -> dict[str, Any]:
        if not diagnostics.allowed(request):
            raise HTTPException(403, "请先解锁管理员诊断")
        response.headers["Cache-Control"] = "no-store"
        with session_scope() as s:
            frame = s.get(Frame, frame_id)
            if frame is None:
                raise HTTPException(404, "帧不存在")
            trace = read_trace(frame.trace_json)
            return {
                "frame_id": frame.id,
                "task_id": frame.task_id,
                "status": frame.status,
                "error": frame.error,
                "steps": len(trace),
                "trace": trace,
            }

    # ---------------------------------------------------------------- 上传

    @app.post("/api/v1/tasks/{task_id}/frames", status_code=202)
    async def upload_frames(
        task_id: str,
        request: Request,
        model: str | None = Form(default=None, min_length=1, max_length=200),
        files: list[UploadFile] = File(...),  # noqa: B008 - FastAPI 标准写法
    ) -> dict[str, Any]:
        ctx = ctx_of(request)
        selected_model = (model or ctx.model).strip()
        if not selected_model:
            raise HTTPException(400, "模型名称不能为空")
        if not files:
            raise HTTPException(400, "没有收到文件")
        saved: list[dict[str, Any]] = []
        with session_scope() as s:
            task = s.get(Task, task_id)
            if task is None:
                raise HTTPException(404, "任务不存在")
            for up in files:
                data = await up.read()
                if not data:
                    continue
                ctype = up.content_type or ""
                if ctype.startswith("video/"):
                    raise HTTPException(
                        400,
                        "视频抽帧需要 ffmpeg，当前环境未安装；请先上传图片。",
                    )
                try:
                    img = load_image(data)
                except Exception as exc:
                    raise HTTPException(400, f"无法解析图片 {up.filename}：{exc}") from exc

                digest = sha256_bytes(data)
                dup = s.execute(
                    select(Frame).where(Frame.task_id == task_id, Frame.sha256 == digest)
                ).scalar_one_or_none()
                if dup is not None:
                    saved.append({"frame_id": dup.id, "dedup": True})
                    continue

                frame = Frame(
                    task_id=task_id, uri="", sha256=digest, width=img.width, height=img.height,
                    requested_model=selected_model
                )
                s.add(frame)
                s.flush()
                frame.uri = ctx.store.save_bytes(task_id, f"{frame.id}.jpg", data)
                saved.append({"frame_id": frame.id, "dedup": False})
            refresh_task(s, task_id)
        return {"task_id": task_id, "accepted": len(saved), "frames": saved}

    # ---------------------------------------------------------------- 事件

    @app.get("/api/v1/events")
    def list_events(
        request: Request,
        hazard_type: str | None = None,
        status: str | None = None,
        only_hazard: bool = True,
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        ctx = ctx_of(request)
        stmt = select(Event)
        if hazard_type:
            stmt = stmt.where(Event.hazard_type == hazard_type)
        if status:
            stmt = stmt.where(Event.status == status)
        if only_hazard:
            stmt = stmt.where(Event.is_hazard.is_(True))
        stmt = stmt.order_by(Event.created_at.desc(), Event.event_id.desc())
        admin = diagnostics.allowed(request)
        with session_scope() as s:
            rows = (s.scalars(stmt.limit(limit).offset(offset)).all() if admin
                    else public_event_page(s, stmt, ctx, limit, offset))
            return {"total": len(rows), "items": [event_dict(e, ctx, admin=admin) for e in rows]}

    @app.get("/api/v1/events/{event_id}")
    def get_event(event_id: str, request: Request) -> dict[str, Any]:
        ctx = ctx_of(request)
        with session_scope() as s:
            event = s.get(Event, event_id)
            if event is None:
                raise HTTPException(404, "事件不存在")
            if not diagnostics.allowed(request):
                if event.is_hazard:
                    siblings = s.scalars(select(Event).where(
                        Event.frame_id == event.frame_id, Event.is_hazard.is_(True)
                    )).all()
                    if event not in public_hazards(siblings, ctx.rules):
                        raise HTTPException(404, "事件不存在")
                return {**event_dict(event, ctx), "reviews": []}
            reviews = (
                s.execute(
                    select(Review).where(Review.event_id == event_id).order_by(Review.created_at)
                )
                .scalars()
                .all()
            )
            return {
                **event_dict(event, ctx, admin=True),
                "reviews": [
                    {
                        "action": r.action,
                        "reason_code": r.reason_code,
                        "note": r.note,
                        "reviewer": r.reviewer,
                        "created_at": _iso(r.created_at),
                    }
                    for r in reviews
                ],
            }

    @app.post("/api/v1/events/{event_id}/review")
    def review_event(event_id: str, body: ReviewAction, request: Request) -> dict[str, Any]:
        if not diagnostics.allowed(request):
            raise HTTPException(403, "请先解锁管理员诊断")
        if body.event_id != event_id:
            raise HTTPException(400, "路径与请求体的 event_id 不一致")
        with session_scope() as s:
            event = s.get(Event, event_id)
            if event is None:
                raise HTTPException(404, "事件不存在")
            if event.status != "draft":
                raise HTTPException(409, f"事件已处理（当前状态 {event.status}）")
            s.add(
                Review(
                    event_id=event_id,
                    action=body.action,
                    reason_code=body.reason_code.value if body.reason_code else None,
                    note=body.note,
                    reviewer=body.reviewer,
                )
            )
            # status 是 reviews 的物化投影，不是业务字段改写
            event.status = "confirmed" if body.action == "confirm" else "rejected"
            s.flush()
            return {"event_id": event_id, "status": event.status}

    # ---------------------------------------------------------------- 统计与导出

    @app.get("/api/v1/stats")
    def get_stats() -> dict[str, Any]:
        with session_scope() as s:
            return stats(s)

    @app.get("/api/v1/export/events.csv")
    def export_events(request: Request, limit: int = Query(5000, ge=1, le=50000)) -> StreamingResponse:
        if not diagnostics.allowed(request):
            raise HTTPException(403, "请先解锁管理员诊断")
        with session_scope() as s:
            rows = export_rows(s, limit=limit)
        header = list(rows[0].keys()) if rows else ["事件ID"]
        lines = [",".join(header)]
        for row in rows:
            lines.append(",".join(_csv_cell(row.get(h, "")) for h in header))
        body = "\ufeff" + "\n".join(lines) + "\n"
        return StreamingResponse(
            iter([body]),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="hazard_events.csv"'},
        )

    # ---------------------------------------------------------------- 前端托管（单端口交付）

    web_dist = Path(st.web_dist)
    index_file = web_dist / "index.html"
    if st.serve_web and index_file.exists():
        assets_dir = web_dist / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa_fallback(full_path: str) -> FileResponse:
            """SPA 回退：/api、/files、/assets 之外的路径都返回 index.html。"""
            if full_path.startswith(("api/", "files/", "assets/")):
                raise HTTPException(404, "Not Found")
            return FileResponse(index_file)
    else:
        log.info(
            "未启用前端托管（serve_web=%s，dist 存在=%s）", st.serve_web, index_file.exists()
        )

    return app



def _csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if any(ch in text for ch in [",", '"', "\n"]):
        return '"' + text.replace('"', '""') + '"'
    return text


app = create_app()

__all__ = ["app", "create_app"]
