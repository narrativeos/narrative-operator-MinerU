"""按需模型生命周期：暖机探测、空闲卸载、空闲收割与 model_status 上报。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import mineru.model.vlm.runtime as vlm_runtime
import mineru.parser.api_server as api_server
from mineru.model.runtime import lifecycle
from mineru.model.runtime.hybrid import AtomModelSingleton, HybridLocalModelContextSingleton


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


def test_build_response_reports_model_status(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    store = api_server.JobStore(db_path=str(tmp_path / "queue.db"))
    rec = api_server._JobRecord(id="job_x", status="running", created_at="2026-11-03T00:00:00Z")

    monkeypatch.setattr(api_server, "models_warm", lambda: False)
    assert store.build_response(rec, access_level="anonymous").model_status == "loading"

    monkeypatch.setattr(api_server, "models_warm", lambda: True)
    assert store.build_response(rec, access_level="anonymous").model_status == "ready"

    rec.status = "queued"
    assert store.build_response(rec, access_level="anonymous").model_status is None
    rec.status = "completed"
    assert store.build_response(rec, access_level="anonymous").model_status is None


def test_job_store_is_idle_tracks_inflight_tasks(tmp_path: Any) -> None:
    store = api_server.JobStore(db_path=str(tmp_path / "queue.db"))
    assert store.is_idle() is True

    async def _run() -> None:
        async def _noop() -> None:
            await asyncio.sleep(30)

        task = asyncio.create_task(_noop())
        store._tasks["job_x"] = task
        await asyncio.sleep(0)
        assert store.is_idle() is False
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        store._tasks.pop("job_x")
        assert store.is_idle() is True

    asyncio.run(_run())


def test_idle_reaper_unloads_after_ttl(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake_unload() -> dict[str, int]:
        calls.append(1)
        return {"vlm": 1, "local": 0}

    monkeypatch.setattr(api_server, "unload_idle_models", fake_unload)
    monkeypatch.setattr(api_server, "_MODEL_IDLE_POLL_S", 0.02)
    store = api_server.JobStore(db_path=str(tmp_path / "queue.db"))

    async def _run() -> None:
        reaper = asyncio.create_task(api_server._model_idle_reaper(store, 0.06))
        await asyncio.sleep(0.3)
        reaper.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reaper

    asyncio.run(_run())
    # 空闲持续超过 TTL 后至少卸载一次，且不会在单次窗口内重复触发。
    assert len(calls) >= 1


def test_idle_reaper_defers_while_jobs_active(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(api_server, "unload_idle_models", lambda: calls.append(1) or {"vlm": 1, "local": 0})
    monkeypatch.setattr(api_server, "_MODEL_IDLE_POLL_S", 0.02)
    store = api_server.JobStore(db_path=str(tmp_path / "queue.db"))
    monkeypatch.setattr(store, "is_idle", lambda: False)

    async def _run() -> None:
        reaper = asyncio.create_task(api_server._model_idle_reaper(store, 0.06))
        await asyncio.sleep(0.25)
        reaper.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reaper

    asyncio.run(_run())
    assert calls == []
