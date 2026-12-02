"""Local desktop API preferences and a real, bounded vision connectivity probe."""
from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import time
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from ..llm.maas import chat_provider_options
from ..service import build_client


class APISettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    base_url: str = Field(min_length=1, max_length=2048)
    api_key: SecretStr | None = None
    vision_model: str = Field(min_length=1, max_length=200)
    ocr_model: str = Field(min_length=1, max_length=200)
    verify_model: str = Field(min_length=1, max_length=200)
    verify_enabled: bool = True

    @field_validator("base_url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("请输入有效的 http 或 https API 地址")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("API 地址不能包含账号、密码、查询参数或片段")
        value = value.rstrip("/")
        value = value.removesuffix("/chat/completions")
        return value


def public_settings(ctx) -> dict:
    st = ctx.settings
    return {"base_url": st.active_base_url, "has_key": st.has_key,
            "vision_model": ctx.model, "ocr_model": st.active_ocr_model,
            "verify_model": st.active_verify_model, "verify_enabled": st.verify_enabled}


def updated_settings(ctx, body: APISettings):
    key = body.api_key.get_secret_value().strip() if body.api_key else ""
    current = ctx.settings
    same_endpoint = body.base_url == current.active_base_url.rstrip("/")
    key = key or (current.active_key if same_endpoint else "")
    common = {"verify_enabled": body.verify_enabled}
    if same_endpoint and current.use_opencode:
        return current.model_copy(update={
            **common, "opencode_api_key": key, "opencode_vision_model": body.vision_model,
            "opencode_ocr_model": body.ocr_model, "opencode_verify_model": body.verify_model,
        })
    return current.model_copy(update={
        **common, "llm_provider": "maas", "maas_base_url": body.base_url, "maas_api_key": key,
        "maas_vision_model": body.vision_model, "maas_ocr_model": body.ocr_model,
        "verify_model": body.verify_model,
    })


SAVED_FIELDS = {
    "llm_provider", "maas_base_url", "maas_api_key", "maas_vision_model", "maas_ocr_model",
    "verify_model", "verify_enabled", "opencode_base_url", "opencode_api_key",
    "opencode_vision_model", "opencode_ocr_model", "opencode_verify_model",
}


def register_runtime_routes(app: FastAPI) -> None:
    @app.get("/api/v1/settings")
    def get_settings(request: Request):
        return public_settings(request.app.state.ctx.snapshot())

    @app.get("/api/v1/settings/models")
    async def list_models(request: Request):
        st = request.app.state.ctx.snapshot().settings
        if not st.has_key:
            raise HTTPException(400, "请先在设置中配置 API Key")
        try:
            async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
                response = await client.get(
                    st.active_base_url.rstrip("/") + "/models",
                    headers={"Authorization": f"Bearer {st.active_key}", **st.llm_extra_headers},
                )
            response.raise_for_status()
            rows = response.json()["data"]
            if not isinstance(rows, list):
                raise TypeError("models data must be a list")
            return sorted({
                row["id"] for row in rows
                if isinstance(row, dict) and isinstance(row.get("id"), str)
                and 0 < len(row["id"]) <= 200 and row["id"].strip()
            })
        except httpx.HTTPStatusError as exc:
            raise HTTPException(
                502, f"模型列表读取失败（HTTP {exc.response.status_code}）"
            ) from exc
        except (httpx.RequestError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(502, "无法读取服务提供的模型列表") from exc

    @app.put("/api/v1/settings")
    def save_settings(body: APISettings, request: Request):
        ctx = request.app.state.ctx
        with ctx.runtime_lock:
            st = updated_settings(ctx, body)
            client = build_client(st)
            path = st.data_dir / "api-settings.json"
            payload = st.model_dump(include=SAVED_FIELDS)
            fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".api-settings-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                os.replace(temp, path)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
            ctx.settings, ctx.client, ctx.model = st, client, st.active_vision_model
            if ctx.meter:
                from dataclasses import replace
                ctx.meter = replace(ctx.meter, ocr_model=st.active_ocr_model)
        return public_settings(ctx.snapshot())

    @app.post("/api/v1/settings/test")
    async def test_settings(body: APISettings, request: Request):
        st = updated_settings(request.app.state.ctx.snapshot(), body)
        if not st.has_key:
            raise HTTPException(400, "请填写 API Key 后测试")
        # Probe vision support using a generated image, never a user's inspection photo.
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), "blue").save(buf, format="PNG")
        url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                res = await client.post(st.active_base_url.rstrip("/") + "/chat/completions",
                    headers={"Authorization": f"Bearer {st.active_key}", **st.llm_extra_headers},
                    json={"model": st.active_vision_model, "max_tokens": 64,
                          **chat_provider_options(st.active_base_url),
                          "messages": [{"role": "user", "content": [
                              {"type": "text", "text": "What color is this image?"},
                              {"type": "image_url", "image_url": {"url": url}}]}]})
            if not res.is_success:
                reasons = {401: "密钥无效或已过期", 403: "无模型访问权限", 404: "地址或模型不存在",
                           429: "额度不足或请求受限"}
                return {"ok": False, "message": reasons.get(res.status_code,
                        "服务返回错误") + f"（HTTP {res.status_code}）"}
            data = res.json()
            content = data.get("choices", [{}])[0].get("message", {}).get("content")
            if not content:
                return {"ok": False, "message": "服务可达，但没有返回有效的模型回复"}
            return {"ok": True, "message": "连接成功，模型已接受测试图片并返回回复",
                    "latency_ms": round((time.monotonic() - started) * 1000)}
        except httpx.TimeoutException:
            return {"ok": False, "message": "连接超时（15秒），请检查地址和网络"}
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            return {"ok": False, "message": "连接失败或响应不符合兼容接口格式，请检查地址和服务"}
