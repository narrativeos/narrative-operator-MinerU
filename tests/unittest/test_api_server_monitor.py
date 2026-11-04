"""内置监控页 /monitor 与 /monitor/state、/monitor/unload 端点。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mineru.parser import api_server
from mineru.parser.api_server import create_app


def _app(tmp_path: Path, **kwargs: Any) -> Any:
    return create_app(
        upload_dir=str(tmp_path / "api"),
        tier="flash",
        job_db_path=str(tmp_path / "queue.db"),
        **kwargs,
    )


def _request_payload(tmp_path: Path) -> api_server.CreateJobRequest:
    source = tmp_path / "demo.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    return api_server.CreateJobRequest.model_validate(
        {
            "files": [{"source": {"type": "local", "path": str(source)}}],
            "tier": "flash",
            "output_formats": ["markdown"],
        }
    )


def test_monitor_page_is_public_html(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        response = client.get("/monitor")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert "MinerU Parse Monitor" in response.text


def test_monitor_state_reports_queue_and_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_server, "models_warm", lambda: False)
    with TestClient(_app(tmp_path)) as client:
        state = client.get("/monitor/state").json()
        assert state["model_status"] == "unloaded"
        assert state["queue"] == {"pending": 0, "running": 0}
        assert state["limits"]["max_concurrent_jobs"] >= 1
        assert state["model_idle_ttl_s"] == 0
        assert isinstance(state["version"], str)


def test_monitor_state_reports_loading_for_running_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_server, "models_warm", lambda: False)
    with TestClient(_app(tmp_path)) as client:
        store: api_server.JobStore = client.app.state.job_store
        store.create(_request_payload(tmp_path), api_server.FileStore(tmp_path / "files"))
        assert store._queue.claim("monitor-test", "parse_job") is not None
        state = client.get("/monitor/state").json()
        assert state["queue"] == {"pending": 0, "running": 1}
        assert state["model_status"] == "loading"


def test_monitor_data_requires_api_key(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path, api_key="secret")) as client:
        assert client.get("/monitor").status_code == 200
        assert client.get("/monitor/state").status_code == 401
        assert client.post("/monitor/unload", json={}).status_code == 401
        headers = {"Authorization": "Bearer secret"}
        assert client.get("/monitor/state", headers=headers).status_code == 200


def test_monitor_unload_idle_and_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(api_server, "unload_idle_models", lambda: calls.append(1) or {"vlm": 0, "local": 0})
    with TestClient(_app(tmp_path)) as client:
        response = client.post("/monitor/unload", json={})
        assert response.status_code == 200
        assert response.json() == {"vlm": 0, "local": 0}
        assert calls == [1]

        store: api_server.JobStore = client.app.state.job_store
        store._tasks["job_busy"] = SimpleNamespace(done=lambda: False)
        busy = client.post("/monitor/unload", json={})
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "jobs_active"
        assert calls == [1]
        store._tasks.pop("job_busy")
