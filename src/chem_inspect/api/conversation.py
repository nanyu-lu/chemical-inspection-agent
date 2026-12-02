"""Persistent conversation turns, with formal inspections delegated to the frame worker."""
from __future__ import annotations

import json
from io import BytesIO
from typing import Annotated, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from ..catalog import catalog_specs
from ..db import Conversation, ConversationMessage, Event, Frame, Task, naive_utcnow, session_scope
from ..imaging import load_image, to_jpeg
from ..llm.mock import MockClient
from ..reference_cases import pixel_digest, reference_cases
from ..storage import sha256_bytes


class Scope(BaseModel):
    mode: Literal["full", "target", "clarify"]
    region: tuple[float, float, float, float] | None = None
    codes: list[str] = Field(default_factory=list, max_length=100)
    label: str = Field(default="", max_length=160)

    @model_validator(mode="after")
    def validate_region(self):
        if self.region:
            x1, y1, x2, y2 = self.region
            if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
                raise ValueError("无效的目标区域")
        return self


def choose_scope(ctx, photo, text: str, model: str) -> Scope:
    if not text:
        return Scope(mode="full")
    if isinstance(ctx.client, MockClient):
        return Scope(mode="clarify", label="演示模式无法理解图文范围。请配置模型 API，或只发图片进行演示。")
    specs = catalog_specs(ctx.settings.config_dir / "sub_items_catalog.yaml")
    if not specs and ctx.check_items:
        specs = ctx.check_items.specs
    options = [(s.sub_code, s.sub_name[:100]) for s in specs]
    preview = photo.copy()
    preview.thumbnail((1280, 1280))
    prompt = (
        "你只负责路由巡检请求，不判断隐患。以下文字优先决定检查范围，图片用于定位。"
        "普通说明、日期、泛泛的帮我看看返回 full。明确指向区域或检查子项返回 target。"
        "凡提到空间位置或特定物体，必须定位唯一目标并在 region 返回相对整图的 "
        "[左,上,右,下]，每个坐标 0 到 1。区域不明、目标找不到或检查项不受支持返回 clarify，"
        "不得降为 full。明确限定子项时仅返回对应 codes，单纯限定区域可用空 codes。"
        "只返回 JSON：mode、region（可为 null）、codes、label（范围名或澄清问题）。\n"
        f"可用子项：{json.dumps(options, ensure_ascii=False)}\n"
        f"用户文字：{json.dumps(text, ensure_ascii=False)}"
    )
    result = ctx.client.chat_vision(to_jpeg(preview), prompt, model=model, json_mode=True)
    scope = Scope.model_validate_json(result.text.strip().removeprefix("```json").removesuffix("```").strip())
    if scope.mode == "target":
        allowed = {s.sub_code for s in specs}
        if (not scope.region and not scope.codes) or set(scope.codes) - allowed:
            return Scope(mode="clarify", label="请明确要检查的区域或软件支持的检查子项。")
    return scope


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=100)
    pinned: bool | None = None


def register_conversations(app: FastAPI, task_detail, diagnostics_allowed) -> None:
    def serialize(s, message, ctx, *, admin):
        return {
            "id": message.id, "text": message.text, "reply": message.reply,
            "scope": message.scope, "reference": message.reference,
            "attachments": [ctx.store.web_path(uri) for uri in json.loads(message.attachments)],
            "task": task_detail(s, message.task_id, ctx, admin=admin) if message.task_id else None,
        }

    @app.get("/api/v1/conversations")
    def conversations():
        with session_scope() as s:
            rows = s.scalars(select(Conversation).where(Conversation.deleted.is_(False)).order_by(
                Conversation.pinned.desc(), Conversation.updated_at.desc(), Conversation.id
            )).all()
            return [{"id": c.id, "title": c.title, "pinned": c.pinned} for c in rows]

    @app.get("/api/v1/conversations/{conversation_id}")
    def conversation(conversation_id: str, request: Request):
        ctx = request.app.state.ctx.snapshot()
        with session_scope() as s:
            c = s.get(Conversation, conversation_id)
            if not c or c.deleted:
                raise HTTPException(404, "会话不存在")
            rows = s.scalars(select(ConversationMessage).where(
                ConversationMessage.conversation_id == c.id
            ).order_by(ConversationMessage.id)).all()
            return {"id": c.id, "title": c.title, "messages": [serialize(s, m, ctx, admin=diagnostics_allowed(request)) for m in rows]}

    @app.patch("/api/v1/conversations/{conversation_id}")
    def update_conversation(conversation_id: str, body: ConversationUpdate):
        with session_scope() as s:
            c = s.get(Conversation, conversation_id)
            if not c or c.deleted:
                raise HTTPException(404, "会话不存在")
            if body.title is not None:
                c.title = body.title
            if body.pinned is not None:
                c.pinned = body.pinned
            return {"id": c.id, "title": c.title, "pinned": c.pinned}

    @app.delete("/api/v1/conversations/{conversation_id}")
    def delete_conversation(conversation_id: str):
        with session_scope() as s:
            c = s.get(Conversation, conversation_id)
            if not c:
                raise HTTPException(404, "会话不存在")
            c.deleted = True
        return {"ok": True}

    @app.post("/api/v1/conversations/send")
    async def send(
        request: Request,
        point_id: Annotated[str, Form()],
        model: Annotated[str, Form(max_length=200)],
        text: Annotated[str, Form(max_length=4000)] = "",
        conversation_id: Annotated[str | None, Form()] = None,
        reference: Annotated[str | None, Form(max_length=200)] = None,
        files: Annotated[list[UploadFile] | None, File()] = None,
    ):
        ctx = request.app.state.ctx.snapshot()
        text, model = text.strip(), model.strip()
        if not model or not (text or files):
            raise HTTPException(400, "请填写模型并添加文字或图片")
        if ctx.points and point_id not in ctx.points:
            raise HTTPException(400, "未知点位")
        if len(files or []) > 10:
            raise HTTPException(400, "每次最多发送 10 张图片")
        photos = []
        for file in files or []:
            try:
                data = await file.read(20 * 1024 * 1024 + 1)
                if len(data) > 20 * 1024 * 1024:
                    raise ValueError("图片超过 20 MiB")
                photos.append(await run_in_threadpool(load_image, data))
            except Exception as exc:
                raise HTTPException(400, "请上传可读取且小于 20 MiB 的图片") from exc

        image_reference = None
        event_reference = None
        history = []
        with session_scope() as s:
            c = s.get(Conversation, conversation_id) if conversation_id else None
            if conversation_id and (not c or c.deleted):
                raise HTTPException(404, "会话不存在")
            recent = s.scalars(select(ConversationMessage).where(
                ConversationMessage.conversation_id == conversation_id
            ).order_by(ConversationMessage.id.desc()).limit(8)).all() if conversation_id else []
            for m in reversed(recent):
                history.append({
                    "text": m.text, "reply": m.reply, "scope": m.scope,
                    "results": result_context(task_detail(s, m.task_id, ctx)) if m.task_id else [],
                })
            if reference:
                kind, _, ref_id = reference.partition(":")
                if kind == "attachment":
                    msg_id, _, index = ref_id.partition(":")
                    msg = s.get(ConversationMessage, int(msg_id)) if msg_id.isdecimal() else None
                    attachments = json.loads(msg.attachments) if msg and msg.conversation_id == conversation_id else []
                    if index.isdecimal() and int(index) < len(attachments):
                        image_reference = attachments[int(index)]
                elif kind in {"frame", "event"}:
                    event = s.get(Event, ref_id) if kind == "event" else None
                    frame = s.get(Frame, event.frame_id if event else ref_id)
                    if frame and conversation_id and s.scalar(select(ConversationMessage.id).where(
                        ConversationMessage.conversation_id == conversation_id,
                        ConversationMessage.task_id == frame.task_id,
                    ).limit(1)):
                        if kind == "frame":
                            image_reference = frame.uri
                        elif event:
                            task = task_detail(s, frame.task_id, ctx, admin=diagnostics_allowed(request))
                            visible = next(
                                (row for item in task["frames"] if item["frame_id"] == frame.id
                                 for row in item["events"] if row["event_id"] == event.event_id),
                                None,
                            )
                            if visible:
                                event_reference = {
                                    "name": visible["check_item_name"], "reason": visible["reason"],
                                    "hazard": visible["is_hazard"], "review": visible["need_manual_review"],
                                    "status": visible["status"],
                                }
                if not (image_reference or event_reference):
                    raise HTTPException(400, "引用内容不属于当前会话或已不存在")

        reply = ""
        scope = Scope(mode="full")
        continuing_scope = False
        if not photos and not reference and recent and recent[0].attachments != "[]":
            # A reply to a clarification can resolve the previous image without uploading it again.
            pending = json.loads(recent[0].attachments)
            if len(pending) == 1:
                continuing_scope = True
                photos = [load_image(ctx.store.read_bytes(pending[0]))]
                routing_text = f"原请求：{recent[0].text}\n最新补充（优先）：{text}"
            else:
                routing_text = text
        else:
            routing_text = text
        if photos:
            try:
                scope = await run_in_threadpool(choose_scope, ctx, photos[0], routing_text, model)
                if continuing_scope and scope.mode == "full" and text not in {"整图巡检", "检查整张图"}:
                    scope = Scope(mode="clarify", label="请说明具体区域，或回复「整图巡检」。")
                if scope.mode == "target" and len(photos) != 1:
                    scope = Scope(mode="clarify", label="定向检查请每次发送一张图片，并说明区域或检查项。")
            except Exception:  # noqa: BLE001 - a routing failure must not widen the scope
                scope = Scope(mode="clarify", label="无法确认文字指定的范围。请重试，或仅发图片执行整图巡检。")
            if scope.mode == "clarify":
                reply = scope.label or "请具体说明图片中的区域或检查项。"
        elif isinstance(ctx.client, MockClient):
            reply = "当前为演示模式。请在设置中连接模型 API 后继续文字对话。"
        else:
            prompt = (
                "你是化工巡检助手。根据下面的会话和巡检记录回答当前问题。"
                "区分疑似隐患、人工确认、待处理和无法判定，不编造证据或正式巡检结论。"
                "如果问题没有足够的图片或结果依据，明确说明并请用户引用相应图片或结果。\n"
                + json.dumps({"history": history, "reference": event_reference, "question": text},
                             ensure_ascii=False)
            )
            try:
                if image_reference:
                    photo = load_image(ctx.store.read_bytes(image_reference))
                    photo.thumbnail((1280, 1280))
                    result = await run_in_threadpool(ctx.client.chat_vision, to_jpeg(photo), prompt, model=model)
                else:
                    result = await run_in_threadpool(ctx.client.chat_text, prompt, model=model)
                reply = result.text.strip() or "模型未返回内容，请重试。"
            except Exception as exc:
                raise HTTPException(502, "模型调用失败，请检查 API 配置或重试。") from exc

        with session_scope() as s:
            c = s.get(Conversation, conversation_id) if conversation_id else None
            if conversation_id and (not c or c.deleted):
                raise HTTPException(404, "会话不存在")
            if c is None:
                c = Conversation(title=text[:40] or "图片巡检")
                s.add(c)
                s.flush()
            c.updated_at = naive_utcnow()
            m = ConversationMessage(conversation_id=c.id, text=text, reply=reply, reference=reference)
            s.add(m)
            s.flush()
            if photos and scope.mode == "clarify":
                m.attachments = json.dumps([
                    ctx.store.save_bytes(c.id, f"{m.id}-{i}.jpg", to_jpeg(photo), sub="chat")
                    for i, photo in enumerate(photos)
                ])
            if photos and scope.mode != "clarify":
                task = Task(point_id=point_id, source="image", total_frames=len(photos))
                s.add(task)
                s.flush()
                m.task_id = task.id
                m.scope = "整图巡检" if scope.mode == "full" else (
                    (scope.label or "指定范围") + (" · 子项 " + "、".join(scope.codes) if scope.codes else "")
                )
                for photo in photos:
                    suffix = "jpg"
                    if pixel_digest(photo) in reference_cases(ctx.settings.config_dir):
                        buffer = BytesIO()
                        photo.save(buffer, format="PNG")
                        data, suffix = buffer.getvalue(), "png"
                    else:
                        data = to_jpeg(photo)
                    frame = Frame(task_id=task.id, uri="", sha256=sha256_bytes(data),
                                  width=photo.width, height=photo.height, requested_model=model,
                                  inspection_scope=scope.model_dump_json() if scope.mode == "target" else None)
                    s.add(frame)
                    s.flush()
                    frame.uri = ctx.store.save_bytes(task.id, f"{frame.id}.{suffix}", data)
            return {"id": c.id, "title": c.title, "message": serialize(s, m, ctx, admin=diagnostics_allowed(request))}


def result_context(task):
    return [
        {"frame": frame["frame_id"], "status": frame["status"], "events": [
            {key: event.get(key) for key in (
                "check_item_name", "reason", "is_hazard", "need_manual_review", "status"
            )} for event in frame["events"][:15]
        ]} for frame in task["frames"][:5]
    ]
