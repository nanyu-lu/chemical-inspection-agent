"""45 项试点 API：一帧 9 条事件、配置暴露、老库迁移。"""

from __future__ import annotations

import sqlite3
import time
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from chem_inspect.db import init_db, reset_db




def _jpg() -> bytes:
    img = Image.new("RGB", (240, 180), (200, 200, 200))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _wait_task(client: TestClient, task_id: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    data: dict = {}
    while time.time() < deadline:
        data = client.get(f"/api/v1/tasks/{task_id}").json()
        if data["status"] in {"done", "failed"}:
            return data
        time.sleep(0.05)
    raise AssertionError(f"任务未完成：{data}")






def test_old_db_migration_adds_columns(tmp_path: Path) -> None:
    reset_db()
    db_path = tmp_path / "old.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE events (event_id TEXT PRIMARY KEY)")
    session = init_db(db_path)
    session.close()
    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(events)")}
    assert {"check_item_code", "sub_item_code", "check_item_name", "detection_mode"} <= cols
    reset_db()
