"""Doclib 服务入口的接线契约：默认配置装载、健康归属与退出顺序。

上游把 `DoclibServer` 改成 `(state, *, config, health, title)` 之后，`create_app()` 与
`main()` 两个入口没有跟着改，两者直接 NameError，而能被它抓到的测试正好全在当时的
跳过表里（见 docs/next/upstream-behavior-review.md 的 D-14 一节）。本文件守住这类
「新形状已落地、老调用点没跟上」的缝：入口必须自己装载配置，不引用模块级默认配置，
也没有可回落的健康单例；跨重启恢复直接落在 parses 表上，不再经过共享队列。
"""

from __future__ import annotations

from doclib_test_utils import authenticated_doclib_config

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from mineru import config as configuration
from mineru.config import Config, LoadedConfig
from mineru.doclib import app as doclib_app
from mineru.doclib import instance_lock
from mineru.doclib.background import parse_server_health as probes
from mineru.doclib.core.db import DatabaseManager
from mineru.doclib.parse_server_state import ParseServerHealth

TEST_LOGGERS = ("mineru", "uvicorn", "uvicorn.error", "uvicorn.access", "py.warnings")


def _clear_test_loggers() -> None:
    for name in TEST_LOGGERS:
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.propagate = True


def _loaded(cfg: Config) -> LoadedConfig:
    """构造与真实入口同形状的装载结果，来源记录对本用例无意义。"""
    return LoadedConfig(config=cfg, sources={}, config_file="unused.yaml", config_file_exists=False)


def test_create_app_without_configuration_loads_the_server_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """省略 cfg 的入口只走启动期装载：装载一次，且不读进程默认配置。"""
    cfg = authenticated_doclib_config(Config(doclib={"log": {"dir": str(tmp_path / "logs")}}, log={"level": "warning"}))
    calls: list[int] = []

    def load() -> LoadedConfig:
        calls.append(1)
        return _loaded(cfg)

    def forbidden_default() -> Config:
        raise AssertionError("entry point read the process default configuration")

    monkeypatch.setattr(doclib_app, "load_doclib_server_config", load)
    monkeypatch.setattr(configuration, "get_config", forbidden_default)
    try:
        state = doclib_app.create_app().state.doclib_state
        assert calls == [1]
        assert state.config is cfg
        # 健康状态每应用一个，不共享模块级对象。
        assert isinstance(state.health, ParseServerHealth)
        assert logging.getLogger("mineru").level == logging.WARNING
    finally:
        _clear_test_loggers()


def test_main_hands_the_loaded_configuration_to_the_server_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`main()` 把 LoadedConfig 收敛成一份 Config 交给 `_run_server`，不改变其内容。"""
    monkeypatch.setattr(instance_lock, "_mineru_home", lambda: str(tmp_path))
    cfg = Config(doclib={"log": {"dir": str(tmp_path / "logs")}})
    seen: list[Config] = []

    monkeypatch.setattr(doclib_app, "load_doclib_server_config", lambda: _loaded(cfg))
    monkeypatch.setattr(doclib_app, "_run_server", seen.append)

    doclib_app.main()

    assert seen == [cfg]


def test_startup_fails_interrupted_parses_without_resuming_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重启恢复的边界：中断的 parsing 行记为 failed(server_restarted)，pending 行原样留着。

    替代已删除的共享队列入队回归：doclib 的队列就是 parses 表，因此恢复不再需要
    向另一个存储镜像状态，也不会自动续跑未开始的任务。
    """

    def skip_background(*args: object, **kwargs: object) -> None:
        """本用例只验证启动恢复，不跑后台循环。"""

    cfg = authenticated_doclib_config(
        Config(
            doclib={
                "data_dir": str(tmp_path),
                "sqlite": {"path": str(tmp_path / "library.sqlite")},
                "log": {"dir": str(tmp_path / "logs")},
            }
        )
    )
    monkeypatch.setattr(doclib_app, "_create_background_task", skip_background)

    async def seed() -> None:
        db = DatabaseManager(cfg.doclib.sqlite.path)
        await db.initialize()
        now = 1_000_000
        for index, status in ((1, "parsing"), (2, "pending")):
            sha = f"{index:x}" * 64
            await db.execute(
                "INSERT INTO docs (sha256, short_id, size_bytes, first_seen_at, updated_at) VALUES (?, ?, 1, ?, ?)",
                (sha, sha[:7], now, now),
            )
            await db.execute(
                "INSERT INTO parses (sha256, tier, page_range, status, privacy, priority, locked_at, created_at, updated_at) "
                "VALUES (?, 'flash', '1', ?, 'local', 0, ?, ?, ?)",
                (sha, status, now if status == "parsing" else None, now, now),
            )
        await db.close()

    asyncio.run(seed())

    app = doclib_app.create_app(cfg)

    async def lifecycle() -> None:
        manager = app.router.lifespan_context(app)
        await manager.__aenter__()
        try:
            db = DatabaseManager(cfg.doclib.sqlite.path)
            await db.initialize()
            rows = await db.fetchall("SELECT status, locked_at, error_code FROM parses ORDER BY id")
            await db.close()
            assert rows[0]["status"] == "failed"
            assert rows[0]["locked_at"] is None
            assert rows[0]["error_code"] == "server_restarted"
            assert rows[1] == {"status": "pending", "locked_at": None, "error_code": None}
        finally:
            await manager.__aexit__(None, None, None)

    try:
        asyncio.run(lifecycle())
    finally:
        _clear_test_loggers()


def test_startup_shares_one_health_object_and_shutdown_stops_only_its_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """startup 的组件共用同一个健康对象；退出时只停本应用持有的托管进程。"""
    events: list[str] = []
    process = SimpleNamespace(pid=4242)

    def skip_background(*args: object, **kwargs: object) -> None:
        """保留真实组件组装，只固定本用例的后台调度时序。"""

    def start(**kwargs: object) -> tuple[object, str, None]:
        events.append("start")
        return process, "http://127.0.0.1:16580", None

    def stop(proc: object, **kwargs: object) -> None:
        """只记录真实交给停止入口的非空进程。"""
        if proc is not None:
            events.append(f"stop:{proc is process}")

    cfg = authenticated_doclib_config(
        Config(
            doclib={
                "data_dir": str(tmp_path),
                "sqlite": {"path": str(tmp_path / "library.sqlite")},
                "log": {"dir": str(tmp_path / "logs")},
            }
        )
    )
    monkeypatch.setattr(doclib_app, "_create_background_task", skip_background)
    monkeypatch.setattr(probes, "start_managed_parse_server", start)
    monkeypatch.setattr(probes, "stop_managed_parse_server", stop)

    async def enable_managed() -> None:
        db = DatabaseManager(cfg.doclib.sqlite.path)
        await db.initialize()
        await db.execute("INSERT OR REPLACE INTO config(key,value) VALUES ('parse_server.local.mode','managed')")
        await db.close()

    asyncio.run(enable_managed())

    app = doclib_app.create_app(cfg)
    state = app.state.doclib_state

    async def lifecycle() -> None:
        manager = app.router.lifespan_context(app)
        await manager.__aenter__()
        try:
            assert state.health is state.health_check.health
            assert state.health is state.ingest_svc.health
            assert state.health is state.parse_queue_svc.health is state.parse_execution_svc.health
            assert state.health.managed_proc is process
        finally:
            await manager.__aexit__(None, None, None)
            assert state.health.managed_proc is None

    try:
        asyncio.run(lifecycle())
    finally:
        _clear_test_loggers()
    assert events == ["start", "stop:True"]
