"""玄创机器人平台 · 第三方视觉算法单文件接入协议（``POST /detect_single``）。

平台协议与内部 45 项接口的差异：
- 平台**同步**调用，超时 15 s，返回**一个**识别值（不是事件数组）；
- 平台只传文件 URL、算法编码 ``type``、巡检项 ``id``，不传图片二进制；
- 平台自己按枚举/阈值判定异常，我们只回 "0/1"；
- 无法识别必须返回失败（``code != 200``），**不能**伪造 "0"。
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..check_items import PilotCheckItems, SubItemSpec
from ..contracts import FrameRef
from ..pipeline import judge_frame_multi, parse_sub_item_output

MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
DEFAULT_PROTOCOL_TIMEOUT = 15


class DetectRequest(BaseModel):
    """协议 §3.2 请求体。字段名必须与平台一致，不允许多余改名。"""

    url: str
    type: str
    timeout: int = Field(default=DEFAULT_PROTOCOL_TIMEOUT, ge=1, le=120)
    id: str = ""


def load_type_map(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _default(doc: dict[str, Any], entry: dict[str, Any], key: str, fallback: str) -> str:
    defaults = doc.get("defaults") or {}
    return str(entry.get(key, defaults.get(key, fallback)))


def fail(message: str, *, code: int = 500) -> JSONResponse:
    """协议 §5：失败时 code 非 200、data 为空，不要编造读数。"""
    return JSONResponse(
        status_code=200,
        content={"code": code, "message": message, "url": None, "data": []},
    )


def ok(value: str, unit: str, image_url: str | None) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={
            "code": 200,
            "message": "识别成功",
            "url": image_url,
            "data": [{"value": value, "unit": unit}],
        },
    )


async def _download(url: str, timeout_s: float) -> bytes:
    async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=True) as c:
        resp = await c.get(url)
        resp.raise_for_status()
        data = resp.content
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise ValueError(f"文件过大：{len(data)} 字节")
    if not data:
        raise ValueError("文件为空")
    return data


def _pick_spec(check_items: PilotCheckItems | None, sub_code: str) -> SubItemSpec | None:
    if check_items is None:
        return None
    for spec in check_items.specs:
        if spec.sub_code == sub_code:
            return spec
    return None


def _single_spec_bundle(base: PilotCheckItems, spec: SubItemSpec) -> PilotCheckItems:
    """把试点配置裁成「只跑这一个子项」，保证一次调用只问一项。"""
    return PilotCheckItems(
        version=base.version,
        prompt_version=base.prompt_version,
        specs=(spec,),
        max_calls_per_frame=1,
        concurrency=1,
        prescreen=False,
    )


def _audit(ctx: Any, entry: dict[str, Any]) -> None:
    """每次调用写一行 JSONL，便于回溯（平台侧也有自己的结果表）。"""
    path = Path(ctx.settings.data_dir) / "detect_single.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def register_detect_routes(app: FastAPI) -> None:
    @app.post("/detect_single")
    async def detect_single(body: DetectRequest, request: Request) -> JSONResponse:
        ctx = request.app.state.ctx.snapshot()
        started = time.monotonic()

        doc = load_type_map(ctx.settings.config_dir / "detect_single.yaml")
        entry = (doc.get("types") or {}).get(body.type)
        if not entry:
            return fail(f"不支持的算法编码 type={body.type}")

        spec = _pick_spec(ctx.check_items, str(entry["sub_code"]))
        if spec is None:
            return fail(f"算法 {body.type} 未在试点中启用（{entry['sub_code']}）")

        budget = min(body.timeout, DEFAULT_PROTOCOL_TIMEOUT)
        try:
            data = await _download(body.url, timeout_s=max(1.0, budget - 1.0))
        except Exception as exc:  # noqa: BLE001 - 下载失败统一按失败返回
            return fail(f"文件无法下载：{exc}")

        frame_ref = FrameRef(
            task_id=f"detect-{(body.id or 'na')}"[:64],
            point_id=body.id or "unknown",
            captured_at=datetime.now(UTC),
            frame_uri=body.url,
        )
        try:
            outcomes = judge_frame_multi(
                data,
                frame_ref=frame_ref,
                point=None,
                client=ctx.client,
                rules=ctx.rules,
                taxonomy=ctx.taxonomy,
                store=ctx.store,
                model=ctx.model,
                check_items=_single_spec_bundle(ctx.check_items, spec),
                network_mode=ctx.settings.network_mode,
                long_side=ctx.settings.max_long_side,
                quality_gate=ctx.settings.quality_gate_enabled,
                roi=ctx.roi,
            )
        except Exception as exc:  # noqa: BLE001 - 计算异常也不能让平台拿到假码
            return fail(f"识别异常：{exc}")

        if not outcomes:
            return fail("未产生识别结果")

        outcome = outcomes[0]
        elapsed_ms = int((time.monotonic() - started) * 1000)
        verdict = outcome.event.verdict

        image_url: str | None = None
        if verdict.evidence_crop_uri:
            image_url = str(request.base_url).rstrip("/") + ctx.store.web_path(
                verdict.evidence_crop_uri
            )

        parsed = None
        if outcome.raw_text:
            try:
                parsed = parse_sub_item_output(outcome.raw_text)
            except Exception:  # noqa: BLE001 - 解析失败按失败处理
                parsed = None

        _audit(
            ctx,
            {
                "at": datetime.now(UTC).isoformat(),
                "type": body.type,
                "item_id": body.id,
                "url": body.url,
                "sub_code": spec.sub_code,
                "ok": outcome.ok,
                "is_hazard": verdict.is_hazard,
                "confidence": verdict.confidence,
                "detection_mode": verdict.detection_mode,
                "reason": verdict.reason,
                "elapsed_ms": elapsed_ms,
                "error": outcome.error,
            },
        )

        if not outcome.ok or parsed is None:
            return fail(outcome.error or "识别失败")
        if verdict.detection_mode == "quality_gate":
            return fail(verdict.reason or "图像质量不合格，请重拍")
        if parsed.undecidable:
            return fail(parsed.reason or "无法判定")
        if elapsed_ms > body.timeout * 1000:
            return fail(f"识别超时（{elapsed_ms} ms > {body.timeout} s）")

        if verdict.is_hazard:
            # 平台只收一个值：只有「高置信隐患」才回 1；
            # 0.45~0.75 属于「判了但没把握」→ 回 500 让人看，不冒充确定结论。
            if verdict.confidence < ctx.rules.conf_review:
                return fail(
                    f"判定把握不足（{verdict.confidence:.2f} < {ctx.rules.conf_review}），转人工复核"
                )
            return ok(
                _default(doc, entry, "value_defect", "1"),
                _default(doc, entry, "unit", ""),
                image_url,
            )
        # 模型说 present=true 但规则判为不成立（低置信度）→ 不能当正常，返回失败
        if parsed.present and not verdict.is_hazard:
            return fail(f"置信度不足（{verdict.confidence:.2f}），未达判定阈值")
        return ok(_default(doc, entry, "value_normal", "0"), _default(doc, entry, "unit", ""), image_url)

