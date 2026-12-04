from io import BytesIO
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from PIL import Image

from chem_inspect.api.app import create_app
from chem_inspect.db import reset_db
from chem_inspect.settings import Settings


@pytest.fixture()
def runtime(tmp_path):
    reset_db()
    st = Settings(_env_file=None, maas_api_key='', data_dir=tmp_path / 'data',
                  config_dir=Path('产品代码/数据与知识/config'), worker_enabled=False)
    with TestClient(create_app(st)) as c:
        yield c, st
    reset_db()


def prefs(**overrides):
    return dict(base_url='https://gateway.test/v1', api_key='secret-test-value',
                vision_model='custom-vision', ocr_model='custom-ocr',
                verify_model='custom-verify', verify_enabled=False, **overrides)


def test_persistence_secret_and_snapshot(runtime):
    c, st = runtime
    ctx = c.app.state.ctx
    before = ctx.snapshot()
    result = c.put('/api/v1/settings', json=prefs())
    assert result.status_code == 200
    assert 'secret-test-value' not in result.text
    assert 'api_key' not in c.get('/api/v1/settings').json()
    assert c.get('/api/v1/health').json()['model'] == 'custom-vision'
    assert ctx.settings.active_ocr_model == 'custom-ocr'
    assert before.model != ctx.model
    assert before.settings.maas_base_url != ctx.settings.maas_base_url
    body = prefs()
    body['api_key'] = ''
    c.put('/api/v1/settings', json=body)
    assert ctx.settings.maas_api_key == 'secret-test-value'
    loaded = Settings(_env_file=None, data_dir=st.data_dir)
    assert loaded.maas_vision_model == 'custom-vision'
    assert loaded.maas_api_key == 'secret-test-value'
    assert (st.data_dir / 'api-settings.json').stat().st_mode & 0o777 == 0o600


def test_invalid_url_not_saved(runtime):
    c, st = runtime
    body = prefs()
    body['base_url'] = 'file:///tmp/private'
    assert c.put('/api/v1/settings', json=body).status_code == 422
    assert not (st.data_dir / 'api-settings.json').exists()


def test_probe_real_vision_and_does_not_save(runtime):
    c, st = runtime
    with respx.mock() as router:
        route = router.post('https://gateway.test/v1/chat/completions').mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "blue"}}]}))
        result = c.post('/api/v1/settings/test', json=prefs()).json()
        assert result['ok']
        assert b'data:image/png;base64,' in route.calls.last.request.content
    assert not (st.data_dir / 'api-settings.json').exists()
    assert c.get('/api/v1/health').json()['mock']


def test_probe_failure_hides_provider_secrets(runtime):
    c, _ = runtime
    with respx.mock() as router:
        router.post('https://gateway.test/v1/chat/completions').mock(
            return_value=httpx.Response(401, text='secret-test-value'))
        result = c.post('/api/v1/settings/test', json=prefs())
        assert result.json()['ok'] is False
        assert 'secret-test-value' not in result.text


def test_model_is_saved_with_frame_and_used_by_worker(runtime, monkeypatch):
    from chem_inspect.worker import FrameWorker
    c, _ = runtime
    task_id = c.post('/api/v1/tasks', json={}).json()['task_id']
    buf = BytesIO()
    Image.new('RGB', (400, 400), 'white').save(buf, format='JPEG')
    result = c.post(f'/api/v1/tasks/{task_id}/frames', data={'model': 'typed-model'},
                    files={'files': ('photo.jpg', buf.getvalue(), 'image/jpeg')})
    assert result.status_code == 202
    frame_id = result.json()['frames'][0]['frame_id']
    captured = {}
    def judge(*args, **kwargs):
        captured['model'] = kwargs['model']
        return []
    monkeypatch.setattr('chem_inspect.worker.judge_frame_multi', judge)
    ctx = c.app.state.ctx
    ctx.model = 'another-default'
    worker = FrameWorker(ctx)
    try:
        worker.process_frame(frame_id)
    finally:
        worker.stop()
    assert captured['model'] == 'typed-model'
    from chem_inspect.db import Frame, session_scope
    with session_scope() as session:
        assert session.get(Frame, frame_id).requested_model == 'typed-model'


def test_probe_timeout_and_missing_key(runtime):
    c, _ = runtime
    body = prefs()
    body['api_key'] = ''
    assert c.post('/api/v1/settings/test', json=body).status_code == 400
    with respx.mock() as router:
        router.post('https://gateway.test/v1/chat/completions').mock(
            side_effect=httpx.ReadTimeout('secret-test-value'))
        result = c.post('/api/v1/settings/test', json=prefs())
        assert not result.json()['ok']
        assert 'secret-test-value' not in result.text


def test_existing_database_gains_model_column(tmp_path):
    import sqlite3

    from sqlalchemy import text

    from chem_inspect.db import init_db
    reset_db()
    path = tmp_path / 'legacy.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE frames (id VARCHAR(64) PRIMARY KEY)')
    s = init_db(path)
    try:
        columns = {row[1] for row in s.execute(text('PRAGMA table_info(frames)'))}
        assert {'requested_model', 'trace_json'} <= columns
    finally:
        s.close()
        reset_db()


def test_switch_from_opencode_to_compatible_endpoint(runtime):
    c, st = runtime
    ctx = c.app.state.ctx
    ctx.settings = ctx.settings.model_copy(update={
        "llm_provider": "opencode",
        "opencode_api_key": "old-key",
        "opencode_vision_model": "old-vision",
    })
    ctx.model = "old-vision"
    assert c.get("/api/v1/settings").json()["base_url"] == ctx.settings.opencode_base_url
    body = prefs()
    body["api_key"] = ""
    assert c.post("/api/v1/settings/test", json=body).status_code == 400
    body["api_key"] = "different-provider-key"
    assert c.put("/api/v1/settings", json=body).status_code == 200
    assert not ctx.settings.use_opencode
    assert ctx.client.base_url == body["base_url"]
    loaded = Settings(_env_file=None, data_dir=st.data_dir, llm_provider="opencode")
    assert not loaded.use_opencode
    assert loaded.active_vision_model == body["vision_model"]
