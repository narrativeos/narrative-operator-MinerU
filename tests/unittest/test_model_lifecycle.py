"""按需模型生命周期：暖机探测、空闲卸载、空闲收割与 model_status 上报。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

import mineru.config as config_module
import mineru.model.vlm.runtime as vlm_runtime
import mineru.parser.api_server as api_server
from mineru.model.runtime import lifecycle
from mineru.model.runtime.hybrid import AtomModelSingleton, HybridLocalModelContextSingleton

from types import SimpleNamespace
from pathlib import Path

from mineru.parser import jobs_service
from mineru.tasks.journal import TaskJournal
from mineru.tasks.service import TaskFileRecord, TaskRecord, TaskStore



def _all_caches() -> list[dict[Any, Any]]:
    return [
        vlm_runtime.ModelSingleton()._models,
        AtomModelSingleton._models,
        HybridLocalModelContextSingleton._models,
    ]


@pytest.fixture(autouse=True)
def _clean_model_caches() -> Any:
    for cache in _all_caches():
        cache.clear()
    yield
    for cache in _all_caches():
        cache.clear()


class _LoadingPredictor:
    is_ready = False


class _ReadyPredictor:
    is_ready = True


def test_models_warm_reflects_local_caches() -> None:
    assert lifecycle.models_warm() is False
    AtomModelSingleton._models[("ocr",)] = object()
    assert lifecycle.models_warm() is True
    AtomModelSingleton._models.clear()
    HybridLocalModelContextSingleton._models[("torch", "cuda")] = object()
    assert lifecycle.models_warm() is True


def test_models_warm_tracks_vlm_readiness() -> None:
    assert lifecycle.models_warm() is False
    vlm_runtime.ModelSingleton()._models["vlm"] = _LoadingPredictor()
    assert lifecycle.models_warm() is False
    vlm_runtime.ModelSingleton()._models["vlm"] = _ReadyPredictor()
    assert lifecycle.models_warm() is True


def test_models_warm_false_when_vlm_still_loading_even_with_local() -> None:
    vlm_runtime.ModelSingleton()._models["vlm"] = _LoadingPredictor()
    AtomModelSingleton._models[("ocr",)] = object()
    assert lifecycle.models_warm() is False


def test_unload_idle_models_clears_every_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[object] = []
    monkeypatch.setattr(
        vlm_runtime.ModelSingleton, "_close_detached", lambda _self, entries: closed.extend(entry[1] for entry in entries)
    )
    sentinel = object()
    vlm_runtime.ModelSingleton()._models["vlm"] = sentinel
    AtomModelSingleton._models[("ocr",)] = object()
    HybridLocalModelContextSingleton._models[("torch", "cpu")] = object()

    counts = lifecycle.unload_idle_models()

    assert counts == {"vlm": 1, "local": 2}
    assert closed == [sentinel]
    assert lifecycle.models_warm() is False


def test_model_singleton_unload_all_returns_count(monkeypatch: pytest.MonkeyPatch) -> None:
    shutdown_calls: list[list[object]] = []
    singleton = vlm_runtime.ModelSingleton()
    monkeypatch.setattr(singleton, "_close_detached", lambda entries: shutdown_calls.append([entry[1] for entry in entries]))
    singleton._models["a"] = object()
    singleton._models["b"] = object()

    assert singleton.unload_all() == 2
    assert singleton._models == {}
    assert len(shutdown_calls) == 1
    assert len(shutdown_calls[0]) == 2
    # 再次卸载为空操作，可安全重复调用。
    assert singleton.unload_all() == 0


def _task_record(task_id: str, status: str) -> TaskRecord:
    """jobs 视图只需要状态与选项，构造一个最小任务记录。"""
    from mineru.tasks.contracts import TaskFileItem, UploadTaskOptions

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


def _view(record: TaskRecord) -> dict:
    """jobs 详情视图（含 fork 独有的 model_status）。"""
    state = SimpleNamespace()
    state.task_journal = SimpleNamespace(queued_ahead=lambda _id: 0)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    return api_server._jobs_view(request, record, "anonymous")


def test_build_response_reports_model_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_server, "models_warm", lambda: False)
    assert _view(_task_record("job_x", "running"))["model_status"] == "loading"

    monkeypatch.setattr(api_server, "models_warm", lambda: True)
    assert _view(_task_record("job_x", "running"))["model_status"] == "ready"

    assert _view(_task_record("job_x", "pending"))["model_status"] is None
    assert _view(_task_record("job_x", "completed"))["model_status"] is None


def _idle_state(tmp_path: Any) -> Any:
    state = SimpleNamespace()
    state.task_store = TaskStore(retention_seconds=60)
    state.task_journal = TaskJournal(tmp_path / "queue.db")
    state.concurrency = 1
    return state


def test_job_store_is_idle_tracks_inflight_tasks(tmp_path: Any) -> None:
    """空闲判定读唯一状态机：有未终态任务即忙。"""
    state = _idle_state(tmp_path)
    assert jobs_service.is_busy(state) is False

    async def _run() -> None:
        record = _task_record("job_x", "running")
        state.task_store._records[record.id] = record
        assert jobs_service.is_busy(state) is True
        record.status = "completed"
        assert jobs_service.is_busy(state) is False
        state.task_store._records.pop(record.id)
        assert jobs_service.is_busy(state) is False

    asyncio.run(_run())
    state.task_journal.close()


def test_idle_reaper_unloads_after_ttl(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake_unload() -> dict[str, int]:
        calls.append(1)
        return {"vlm": 1, "local": 0}

    monkeypatch.setattr(api_server, "unload_idle_models", fake_unload)
    monkeypatch.setattr(api_server, "_MODEL_IDLE_POLL_S", 0.02)
    state = _idle_state(tmp_path)

    async def _run() -> None:
        reaper = asyncio.create_task(api_server._model_idle_reaper(state, 0.06))
        await asyncio.sleep(0.3)
        reaper.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reaper

    asyncio.run(_run())
    # 空闲持续超过 TTL 后至少卸载一次，且不会在单次窗口内重复触发。
    assert len(calls) >= 1
    state.task_journal.close()


def test_idle_reaper_defers_while_jobs_active(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(api_server, "unload_idle_models", lambda: calls.append(1) or {"vlm": 1, "local": 0})
    monkeypatch.setattr(api_server, "_MODEL_IDLE_POLL_S", 0.02)
    state = _idle_state(tmp_path)

    async def _run() -> None:
        state.task_store._records["job_active"] = _task_record("job_active", "running")
        reaper = asyncio.create_task(api_server._model_idle_reaper(state, 0.06))
        await asyncio.sleep(0.25)
        reaper.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reaper

    asyncio.run(_run())
    assert calls == []
    state.task_journal.close()


def _published_idle_ttl(app: Any) -> int:
    """进一次 lifespan 读 /monitor/state 里发布的空闲 TTL。"""
    with TestClient(app) as client:
        return int(client.get("/monitor/state").json()["model_idle_ttl_s"])


def test_create_app_reads_idle_ttl_from_config(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """不传参数时空闲 TTL 取 model.idle_ttl_s，不是写死的常数。"""
    monkeypatch.setattr(api_server, "get_config", lambda: config_module.PatchedConfig(model={"idle_ttl_s": 42}))
    app = api_server.create_app(upload_dir=str(tmp_path / "api"), tiers=("flash",), job_db_path=str(tmp_path / "queue.db"))
    assert _published_idle_ttl(app) == 42


def test_create_app_keeps_models_resident_when_ttl_is_zero(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """model.idle_ttl_s 为 0 时常驻不卸载。"""
    monkeypatch.setattr(api_server, "get_config", lambda: config_module.PatchedConfig(model={"idle_ttl_s": 0}))
    app = api_server.create_app(upload_dir=str(tmp_path / "api"), tiers=("flash",), job_db_path=str(tmp_path / "queue.db"))
    assert _published_idle_ttl(app) == 0
