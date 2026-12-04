"""玄创平台 /detect_single 兼容接口：枚举值映射与失败语义（不调用真实模型）。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from chem_inspect.api import detect as detect_mod
from chem_inspect.api.app import create_app
from chem_inspect.db import reset_db
from chem_inspect.llm.mock import MockClient
from chem_inspect.settings import Settings


def _textured() -> bytes:
    buf = BytesIO()
    Image.effect_noise((800, 600), 60).convert("RGB").save(buf, format="JPEG", quality=88)
    return buf.getvalue()


@pytest.fixture()
def make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """构造带自有 Mock 客户端的 app；图片下载直接返回内存字节或抛错。"""

    @contextmanager
    def _factory(
        *,
        sub_json: str | None = None,
        quality_gate: bool = False,
        image_bytes: bytes | None = None,
        download_error: str | None = None,
    ) -> Iterator[TestClient]:
        reset_db()
        settings = Settings(
            maas_api_key="",
            data_dir=tmp_path / "data",
            config_dir=Path("产品代码/数据与知识/config"),
            worker_enabled=False,

            quality_gate_enabled=quality_gate,
        )
        payload = image_bytes if image_bytes is not None else _textured()

        async def _fake_download(url: str, timeout_s: float) -> bytes:
            if download_error:
                raise RuntimeError(download_error)
            return payload

        monkeypatch.setattr(detect_mod, "_download", _fake_download)

        app = create_app(settings)
        with TestClient(app) as c:
            if sub_json is not None:
                app.state.ctx.client = MockClient(sub_item_json=sub_json)
            yield c
        reset_db()

    return _factory


def _post(c: TestClient, **overrides) -> dict:
    body = {
        "url": "http://192.168.10.10:9800/samples/a.jpg",
        "type": "chem_6_11",
        "timeout": 15,
        "id": "inspection-item-001",
    }
    body.update(overrides)
    r = c.post("/detect_single", json=body)
    assert r.status_code == 200  # 协议：失败也用 HTTP 200 + 非 200 业务码
    return r.json()


@pytest.mark.parametrize("algorithm", ["chem_6_11", "chem_54_1"])
def test_normal_returns_zero(make_client, algorithm) -> None:
    with make_client() as c:
        data = _post(c, type=algorithm)
    assert data["code"] == 200
    assert data["data"] == [{"value": "0", "unit": ""}]
    assert data["url"] and data["url"].startswith("http://testserver/files/")


def test_defect_returns_one(make_client) -> None:
    sub = json.dumps(
        {
            "present": True,
            "confidence": 0.93,
            "evidence": "左上法兰有两处螺栓空位，螺纹见锈蚀",
            "bbox": [120, 340, 480, 610],
            "undecidable": False,
            "reason": "",
        },
        ensure_ascii=False,
    )
    with make_client(sub_json=sub) as c:
        data = _post(c)
    assert data["code"] == 200
    assert data["data"][0]["value"] == "1"


def test_undecidable_returns_failure(make_client) -> None:
    sub = json.dumps(
        {
            "present": False,
            "confidence": 0.1,
            "evidence": "",
            "bbox": None,
            "undecidable": True,
            "reason": "整图看不清丝扣",
        },
        ensure_ascii=False,
    )
    with make_client(sub_json=sub) as c:
        data = _post(c, type="chem_6_13")
    assert data["code"] == 500
    assert data["data"] == []
    assert data["url"] is None


def test_low_confidence_present_is_failure_not_normal(make_client) -> None:
    """present=true 但置信度低于阈值：不能当正常返回，必须是失败。"""
    sub = json.dumps(
        {
            "present": True,
            "confidence": 0.2,
            "evidence": "疑似螺栓缺失，但看不清",
            "bbox": None,
            "undecidable": False,
            "reason": "",
        },
        ensure_ascii=False,
    )
    with make_client(sub_json=sub) as c:
        data = _post(c)
    assert data["code"] == 500
    assert data["data"] == []


def test_medium_confidence_hazard_returns_failure(make_client) -> None:
    """0.45~0.75：规则判隐患，但平台通道不给确定值，回 500 转人工。"""
    sub = json.dumps(
        {
            "present": True,
            "confidence": 0.55,
            "evidence": "疑似螺栓缺失，但看不清",
            "bbox": [100, 100, 300, 300],
            "undecidable": False,
            "reason": "",
        },
        ensure_ascii=False,
    )
    with make_client(sub_json=sub) as c:
        data = _post(c)
    assert data["code"] == 500
    assert "把握不足" in data["message"]
    assert data["data"] == []


def test_unknown_type_is_failure(make_client) -> None:
    with make_client() as c:
        data = _post(c, type="not_exist")
    assert data["code"] == 500
    assert data["data"] == []


def test_quality_gate_blocks_model(make_client) -> None:
    flat = Image.new("RGB", (800, 600), (128, 128, 128))
    buf = BytesIO()
    flat.save(buf, format="JPEG", quality=88)
    with make_client(quality_gate=True, image_bytes=buf.getvalue()) as c:
        data = _post(c)
    assert data["code"] == 500
    assert "质量" in data["message"] or "模糊" in data["message"]


def test_download_failure_is_failure(make_client) -> None:
    with make_client(download_error="connect refused") as c:
        data = _post(c)
    assert data["code"] == 500
    assert "无法下载" in data["message"]


def test_audit_log_written(make_client, tmp_path: Path) -> None:
    with make_client() as c:
        _post(c)
    log = tmp_path / "data" / "detect_single.jsonl"
    assert log.exists()
    line = log.read_text(encoding="utf-8").strip().splitlines()[-1]
    entry = json.loads(line)
    assert entry["type"] == "chem_6_11"
    assert entry["sub_code"] == "6.11"
