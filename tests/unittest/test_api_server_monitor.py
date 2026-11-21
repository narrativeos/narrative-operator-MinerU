"""内置监控页 /monitor 与 /monitor/state、/monitor/unload 端点。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mineru.parser import api_server
from mineru.tasks.contracts import TaskFileItem, UploadTaskOptions
from mineru.tasks.service import TaskFileRecord, TaskRecord


def _task_record(task_id: str, status: str = "running") -> TaskRecord:
    """监控页只读投影用得到最小任务记录。"""
    options = UploadTaskOptions.model_validate({"tier": "flash", "output_formats": ["default"]})
    record = TaskRecord(
        id=task_id,
        backend=None,
        options=options,
        inputs=[TaskFileItem(file_name="a.pdf", file_id="f0", sha256sum="a" * 64, bytes=8)],
        directory=Path("/tmp"),
        expires_at=0,
        file_states=[TaskFileRecord(backend=None, file_id="f0", file_name="a.pdf", status=status)],
    )
    record.status = status
    return record
from mineru.parser.api_server import create_app


def _app(tmp_path: Path, **kwargs: Any) -> Any:
    # 测试里不让空闲收割器跟宿主配置较劲：默认钉住为常驻，需要时由调用方覆盖。
    kwargs.setdefault("model_idle_ttl_s", 0)
    return create_app(
        upload_dir=str(tmp_path / "api"),
        tiers=("flash",),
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
        # 本用例显式钉住常驻（model_idle_ttl_s=0）；默认取值由配置用例覆盖。
        assert state["model_idle_ttl_s"] == 0
        assert isinstance(state["version"], str)


def test_monitor_state_reports_loading_for_running_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_server, "models_warm", lambda: False)
    with TestClient(_app(tmp_path)) as client:
        record = _task_record("job_running")
        try:
            client.app.state.task_store._records[record.id] = record
            client.app.state.task_journal.reserve(record.id, record.options, record.inputs)
            state = client.get("/monitor/state").json()
        finally:
            client.app.state.task_store._records.pop(record.id, None)
    # 观察后镜像与状态机一致：待排已转执行中。
    assert state["queue"] == {"pending": 0, "running": 1}
    assert state["model_status"] == "loading"


def test_monitor_data_requires_api_key(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path, api_key="secret")) as client:
        assert client.get("/monitor").status_code == 200
        assert client.get("/monitor/state").status_code == 401
        assert client.post("/monitor/unload", json={}).status_code == 401
        headers = {"Authorization": "Bearer secret"}
        assert client.get("/monitor/state", headers=headers).status_code == 200


class _VlmProbeResponse:
    """空闲休眠状态端点的响应替身。"""

    def __init__(self, status_code: int = 200, payload: Any = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def _vlm_config(server_url: str, api_key: str = "") -> api_server.VlmConfig:
    return api_server.VlmConfig(engine="vllm", server_url=server_url, api_key=api_key)


def test_monitor_state_includes_remote_vlm_sleep_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """本进程说「已卸载」不等于显存降了：独立 VLM 服务那一份要单独问。"""
    seen: list[dict[str, Any]] = []

    def fake_get(url: str, **kwargs: Any) -> _VlmProbeResponse:
        seen.append({"url": url, **kwargs})
        return _VlmProbeResponse(
            200,
            {
                "object": "vlm_idle_status",
                "supported": True,
                "sleeping": True,
                "idle_for_s": 311.0,
                "idle_ttl_s": 300.0,
                "in_flight": 0,
            },
        )

    monkeypatch.setattr(api_server.httpx, "get", fake_get)
    monkeypatch.setattr(api_server, "models_warm", lambda: False)
    with TestClient(_app(tmp_path, vlm_config=_vlm_config("http://127.0.0.1:8402/v1", api_key="k"))) as client:
        state = client.get("/monitor/state").json()

    assert state["model_status"] == "unloaded"
    assert state["vlm"]["status"] == "sleeping"
    assert state["vlm"]["idle_for_s"] == 311.0
    assert seen[0]["url"].endswith("/v1/idle_status")
    assert seen[0]["headers"] == {"Authorization": "Bearer k"}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (None, None),
        ({"object": "something_else"}, None),
        ({"object": "vlm_idle_status", "supported": True, "sleeping": None}, "unknown"),
        ({"object": "vlm_idle_status", "supported": True, "sleeping": False}, "resident"),
        ({"object": "vlm_idle_status", "supported": True, "sleeping": True}, "sleeping"),
    ],
)
def test_remote_vlm_probe_degrades_without_a_supported_endpoint(
    monkeypatch: pytest.MonkeyPatch, payload: Any, expected: str | None
) -> None:
    """第三方 VLM 端点没这个能力时降级：要么不写，要么写 unknown，不能猜。"""
    response = _VlmProbeResponse(200, payload)
    monkeypatch.setattr(api_server.httpx, "get", lambda url, **kwargs: response)
    status = api_server._remote_vlm_idle_status(_vlm_config("http://127.0.0.1:8402/v1"), 0.4)
    assert (status or {}).get("status") == expected


def test_remote_vlm_probe_skipped_without_a_server_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """没配远端 VLM（内联引擎）时不发探测请求。"""

    def fail_get(url: str, **kwargs: Any) -> Any:
        raise AssertionError("没有远端 VLM 时不该发探测请求")

    monkeypatch.setattr(api_server.httpx, "get", fail_get)
    assert api_server._remote_vlm_idle_status(_vlm_config(""), 0.4) is None


def test_monitor_unload_idle_and_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(api_server, "unload_idle_models", lambda: calls.append(1) or {"vlm": 0, "local": 0})
    with TestClient(_app(tmp_path)) as client:
        response = client.post("/monitor/unload", json={})
        assert response.status_code == 200
        assert response.json() == {"vlm": 0, "local": 0}
        assert calls == [1]

        client.app.state.task_store._records["job_busy"] = _task_record("job_busy")
        busy = client.post("/monitor/unload", json={})
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "jobs_active"
        assert calls == [1]
        client.app.state.task_store._records.pop("job_busy")
