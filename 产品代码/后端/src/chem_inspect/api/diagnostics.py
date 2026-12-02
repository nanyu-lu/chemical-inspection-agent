"""Local administrator access to frame diagnostics."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from getpass import getpass
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..paths import is_frozen
from ..settings import get_settings

COOKIE = "chem_diagnostics"
SESSION_SECONDS = 1800


def password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


def read_password(path: Path) -> tuple[bytes, bytes] | None:
    try:
        salt, digest = path.read_text().split(":")
        return bytes.fromhex(salt), bytes.fromhex(digest)
    except (OSError, ValueError):
        return None


def save_password(path: Path, password: str) -> tuple[bytes, bytes]:
    salt = secrets.token_bytes(16)
    digest = password_digest(password, salt)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(f"{salt.hex()}:{digest.hex()}")
    return salt, digest


class Unlock(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class SetupPassword(BaseModel):
    password: str = Field(min_length=12, max_length=256)


def local_desktop(request: Request) -> bool:
    return (
        is_frozen()
        and request.client is not None
        and request.client.host in {"127.0.0.1", "::1"}
        and request.url.hostname in {"localhost", "127.0.0.1", "::1"}
    )


class DiagnosticsAccess:
    def __init__(self, path: Path):
        self.path = path
        self.password = read_password(path)
        self.sessions: dict[str, float] = {}
        self.next_attempt = 0.0

    def allowed(self, request: Request) -> bool:
        return self.sessions.get(request.cookies.get(COOKIE, ""), 0) > time.monotonic()

    def start_session(self, request: Request, response: Response, now: float) -> None:
        self.sessions = {key: end for key, end in self.sessions.items() if end > now}
        self.sessions.pop(request.cookies.get(COOKIE, ""), None)
        token = secrets.token_urlsafe(32)
        self.sessions[token] = now + SESSION_SECONDS
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=request.url.scheme == "https", samesite="strict",
                            path="/api/v1")

    def register(self, app: FastAPI) -> None:
        @app.get("/api/v1/diagnostics/access")
        async def access(request: Request):
            return {"configured": self.password is not None, "unlocked": self.allowed(request),
                    "can_setup": not self.path.exists() and local_desktop(request),
                    "can_login": local_desktop(request)}

        @app.post("/api/v1/diagnostics/setup")
        async def setup(body: SetupPassword, request: Request):
            if not local_desktop(request):
                raise HTTPException(403, "仅可在本机桌面版初始化管理员密码")
            if not body.password.strip():
                raise HTTPException(422, "请输入有效的管理员密码")
            try:
                self.password = save_password(self.path, body.password)
            except FileExistsError as exc:
                raise HTTPException(409, "管理员密码已设置") from exc
            return {"configured": True, "unlocked": False, "can_setup": False}

        @app.post("/api/v1/diagnostics/unlock")
        async def unlock(body: Unlock, request: Request, response: Response):
            if self.password is None:
                raise HTTPException(403, "请由部署人员配置诊断密码")
            now = time.monotonic()
            if now < self.next_attempt:
                raise HTTPException(429, "请稍后再试")
            self.next_attempt = now + 2
            salt, digest = self.password
            if not hmac.compare_digest(password_digest(body.password, salt), digest):
                raise HTTPException(401, "诊断密码错误")
            self.start_session(request, response, now)
            return {"configured": True, "unlocked": True, "can_setup": False}

        @app.post("/api/v1/diagnostics/login")
        async def login(request: Request, response: Response):
            if not local_desktop(request) or request.headers.get("X-ChemInspect-Desktop") != "1":
                raise HTTPException(403, "仅可在本机桌面版进入管理员界面")
            self.start_session(request, response, time.monotonic())
            return {"unlocked": True, "can_login": True}

        @app.post("/api/v1/diagnostics/lock")
        async def lock(request: Request, response: Response):
            self.sessions.pop(request.cookies.get(COOKIE, ""), None)
            response.delete_cookie(COOKIE, path="/api/v1")
            return {"configured": self.password is not None, "unlocked": False,
                    "can_setup": not self.path.exists() and local_desktop(request),
                    "can_login": local_desktop(request)}


def read_trace(raw: str | None) -> list[dict]:
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def configure() -> None:
    password = getpass("设置诊断密码（至少 12 个字符）：")
    if not 12 <= len(password) <= 256 or password != getpass("再次输入："):
        raise SystemExit("密码长度须为 12–256 个字符，且两次输入一致。")
    path = get_settings().data_dir / "diagnostics-password"
    path.parent.mkdir(parents=True, exist_ok=True)
    save_password(path, password)
    print("诊断密码已配置，重启应用后生效。")


if __name__ == "__main__":
    configure()
