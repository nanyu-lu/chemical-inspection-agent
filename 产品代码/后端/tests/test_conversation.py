from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from chem_inspect.api.app import create_app
from chem_inspect.api.conversation import Scope
from chem_inspect.db import reset_db
from chem_inspect.llm.base import LLMResult
from chem_inspect.settings import Settings
from chem_inspect.worker import FrameWorker


@pytest.fixture()
def runtime(tmp_path):
    reset_db()
    settings = Settings(_env_file=None, data_dir=tmp_path / "data",
                        config_dir=Path("产品代码/数据与知识/config"), worker_enabled=False)
    with TestClient(create_app(settings)) as client:
        yield client, settings
    reset_db()


def photograph():
    file = BytesIO()
    Image.new("RGB", (900, 600), "white").save(file, "JPEG")
    return {"files": ("image.jpg", file.getvalue(), "image/jpeg")}


def send(client, text="", files=None, **extra):
    response = client.post(
        "/api/v1/conversations/send",
        data={"model": "vision", "point_id": "WH-A-03", "text": text, **extra},
        files=files,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_targeted_turn_crops_and_restricts_worker_checks(runtime, monkeypatch):
    client, _ = runtime
    ctx = client.app.state.ctx
    code = ctx.check_items.specs[0].sub_code
    monkeypatch.setattr("chem_inspect.api.conversation.choose_scope", lambda *_: Scope(
        mode="target", region=(0, 0, 0.5, 0.5), codes=[code], label="左上角法兰",
    ))
    turn = send(client, "只检查左上角法兰", photograph())
    frame = turn["message"]["task"]["frames"][0]
    assert turn["message"]["scope"] == f"左上角法兰 · 子项 {code}"
    assert frame["width"] == 900

    def judge(data, **kwargs):
        assert Image.open(BytesIO(data)).size == (450, 300)
        assert [spec.sub_code for spec in kwargs["check_items"].specs] == [code]
        assert kwargs["roi"] is None and kwargs["meter"] is None
        return []

    monkeypatch.setattr("chem_inspect.worker.judge_frame_multi", judge)
    worker = FrameWorker(ctx)
    try:
        worker.process_frame(frame["frame_id"])
    finally:
        worker.stop()
    saved = client.get(f"/api/v1/conversations/{turn['id']}").json()
    assert saved["messages"][0]["task"]["frames"][0]["status"] == "done"


def test_follow_up_reads_history_and_explicit_image(runtime):
    client, _ = runtime
    first = send(client, files=photograph())
    frame = first["message"]["task"]["frames"][0]

    class Vision:
        def chat_vision(self, image, prompt, **kwargs):
            assert Image.open(BytesIO(image)).size == (900, 600)
            assert "整图巡检" in prompt
            assert "这张图" in prompt
            return LLMResult(text="请等待巡检结束", model="vision", latency_ms=1)

    client.app.state.ctx.client = Vision()
    second = send(client, "这张图检查完了吗？", conversation_id=first["id"],
                  reference=f"frame:{frame['frame_id']}")
    assert first["id"] == second["id"]
    assert second["message"]["reply"] == "请等待巡检结束"
    assert second["message"]["task"] is None


def test_scope_failure_does_not_schedule_full_inspection(runtime, monkeypatch):
    client, _ = runtime

    def unavailable(*args):
        raise ValueError("invalid response")

    monkeypatch.setattr("chem_inspect.api.conversation.choose_scope", unavailable)
    first = send(client, "只看那里", photograph())
    assert first["message"]["task"] is None
    assert first["message"]["attachments"]
    monkeypatch.setattr("chem_inspect.api.conversation.choose_scope", lambda *_: Scope(
        mode="target", region=(0, 0, 0.5, 0.5), label="左上",
    ))
    second = send(client, "左上角", conversation_id=first["id"])
    assert second["message"]["task"] is not None


def test_manage_conversation_preserves_inspection_task(runtime):
    client, _ = runtime
    first = send(client, files=photograph())
    second = send(client, "第二个会话")
    base = "/api/v1/conversations"
    path = f"{base}/{first['id']}"
    assert client.patch(path, json={"title": "  "}).status_code == 422
    assert client.patch(path, json={"title": "巡检记录", "pinned": True}).json() == {
        "id": first["id"], "title": "巡检记录", "pinned": True,
    }
    assert client.get(base).json()[0]["id"] == first["id"]
    assert client.get(path).json()["title"] == "巡检记录"
    assert client.patch(path, json={"pinned": False}).status_code == 200
    assert client.get(base).json()[0]["id"] == second["id"]
    assert client.delete(path).status_code == 200
    assert client.get(path).status_code == 404
    assert [row["id"] for row in client.get(base).json()] == [second["id"]]
    task_id = first["message"]["task"]["task_id"]
    assert client.get(f"/api/v1/tasks/{task_id}").status_code == 200


def test_full_trace_requires_diagnostics_unlock(tmp_path):
    from chem_inspect.api.diagnostics import password_digest
    from chem_inspect.db import Frame, session_scope

    settings = Settings(_env_file=None, data_dir=tmp_path / "data",
                        config_dir=Path("产品代码/数据与知识/config"), worker_enabled=False)
    settings.data_dir.mkdir()
    password = "diagnostics-test-password"
    salt = b"diagnostics-test"
    (settings.data_dir / "diagnostics-password").write_text(
        f"{salt.hex()}:{password_digest(password, salt).hex()}"
    )
    reset_db()
    try:
        with TestClient(create_app(settings)) as client:
            turn = send(client, files=photograph())
            task = turn["message"]["task"]
            frame_id = task["frames"][0]["frame_id"]
            with session_scope() as session:
                frame = session.get(Frame, frame_id)
                frame.status = "done"
                frame.trace_json = '[{"step":"judge","prompt":"PRIVATE_PROMPT","raw":"PRIVATE_RAW"}]'
            trail = f"/api/v1/frames/{frame_id}/trace"
            task_path = f"/api/v1/tasks/{task['task_id']}"
            for path in (task_path, f"/api/v1/conversations/{turn['id']}"):
                body = client.get(path).text
                assert '"summary":' not in body and '"trace":' not in body
                assert "PRIVATE_" not in body
            assert client.get(trail).status_code == 403
            assert client.post("/api/v1/diagnostics/unlock", json={"password": password}).status_code == 200
            trace = client.get(trail)
            assert trace.headers["Cache-Control"] == "no-store"
            assert trace.json()["trace"][0]["prompt"] == "PRIVATE_PROMPT"
            assert "PRIVATE_" not in client.get(task_path).text
            assert client.post("/api/v1/diagnostics/lock").status_code == 200
            assert client.get(trail).status_code == 403
    finally:
        reset_db()


def test_desktop_diagnostics_setup_is_local_and_one_time(runtime, monkeypatch):
    client, settings = runtime
    path = "/api/v1/diagnostics"
    payload = {"password": "initial-diagnostics-password"}
    assert client.get(f"{path}/access").json()["can_setup"] is False
    assert client.post(f"{path}/setup", json=payload).status_code == 403
    monkeypatch.setattr("chem_inspect.api.diagnostics.local_desktop", lambda _: True)
    assert client.get(f"{path}/access").json()["can_setup"] is True
    assert client.post(f"{path}/setup", json=payload).json() == {
        "configured": True, "unlocked": False, "can_setup": False,
    }
    assert payload["password"] not in (settings.data_dir / "diagnostics-password").read_text()
    assert client.post(f"{path}/setup", json=payload).status_code == 409
    assert client.post(f"{path}/unlock", json=payload).status_code == 200
