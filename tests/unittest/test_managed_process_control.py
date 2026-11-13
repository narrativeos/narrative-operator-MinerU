from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from types import TracebackType
from unittest.mock import Mock

import pytest

from mineru.parser.process_control import (
    CONTROL_ENV,
    ManagedProcessControl,
    ManagedProcessControlWatcher,
)


def test_managed_process_control_sends_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    control = ManagedProcessControl.create()
    shutdown = threading.Event()
    monkeypatch.setenv(CONTROL_ENV, control.child_env()[CONTROL_ENV])
    watcher = ManagedProcessControlWatcher.from_environment(shutdown.set)
    assert watcher is not None

    control.start_accepting()
    watcher.start()
    try:
        assert control.request_shutdown(timeout_sec=2.0) is True
        assert shutdown.wait(timeout=2.0) is True
    finally:
        watcher.close()
        control.close()
    if control.family == "AF_UNIX":
        assert not Path(control.address).exists()


def test_managed_process_control_eof_requests_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    control = ManagedProcessControl.create()
    shutdown = threading.Event()
    monkeypatch.setenv(CONTROL_ENV, control.child_env()[CONTROL_ENV])
    watcher = ManagedProcessControlWatcher.from_environment(shutdown.set)
    assert watcher is not None

    control.start_accepting()
    watcher.start()
    assert control._connection_ready.wait(timeout=2.0)
    control.close()
    try:
        assert shutdown.wait(timeout=2.0) is True
    finally:
        watcher.close()


def test_managed_process_control_watcher_is_absent_without_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(CONTROL_ENV, raising=False)

    assert ManagedProcessControlWatcher.from_environment(lambda: None) is None


def test_managed_process_control_rejects_invalid_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTROL_ENV, "AF_UNIX:/tmp/only-two-fields")

    with pytest.raises(ValueError, match="invalid managed process control configuration"):
        ManagedProcessControlWatcher.from_environment(lambda: None)


def test_managed_process_control_works_across_subprocess() -> None:
    control = ManagedProcessControl.create()
    env = os.environ.copy()
    env.update(control.child_env())
    child_code = """
import sys
import threading
from mineru.parser.process_control import ManagedProcessControlWatcher

shutdown = threading.Event()
watcher = ManagedProcessControlWatcher.from_environment(shutdown.set)
if watcher is None:
    sys.exit(2)
watcher.start()
if not shutdown.wait(timeout=35):
    sys.exit(3)
watcher.close()
"""

    control.start_accepting()
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )
    try:
        # 这里的预算要覆盖「冷解释器 + mineru 包导入」：request_shutdown 会先置位再等子进程连上，
        # 子进程却要先 import 完才能建立控制连接。3 秒在空载机器上够，在满载套件里就是抛硬币——
        # 生产调用方（router worker 停止、gradio 托管服务、doclib 健康回收）面对的是已经连上
        # 的子进程，同样的预算在它们那里是「等待确认」而不是「等待启动」，不跟着改。
        sent = control.request_shutdown(timeout_sec=30.0)
        stdout, stderr = proc.communicate(timeout=40)
        assert sent is True, f"stdout={stdout!r} stderr={stderr!r} returncode={proc.returncode}"
        assert proc.returncode == 0, f"stdout={stdout!r} stderr={stderr!r}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
        control.close()


def test_managed_control_close_cannot_reinstall_accepted_connection() -> None:
    """连接安装前关闭通道，监听线程恢复后必须关闭迟到连接并保持资源已释放。"""
    entered = threading.Event()
    release = threading.Event()
    main_thread = threading.current_thread()
    lock = threading.Lock()

    class PausedWorkerLock:
        """把监听线程暂停在加锁之前，让主线程确定性地先完成关闭。"""

        def __enter__(self) -> None:
            """监听线程首次加锁时等待，主线程关闭时可直接取得锁。"""
            if threading.current_thread() is not main_thread and not entered.is_set():
                entered.set()
                assert release.wait(timeout=2)
            lock.acquire()

        def __exit__(
            self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
        ) -> None:
            """释放底层锁，让关闭和安装连接继续按既定时序执行。"""
            lock.release()

    connection = Mock()
    listener = Mock(accept=Mock(return_value=connection))
    control = ManagedProcessControl(listener, "AF_PIPE", "test-only", b"test")
    control._lock = PausedWorkerLock()
    control.start_accepting()
    try:
        assert entered.wait(timeout=2)
        control.close()
    finally:
        release.set()
        control._accept_thread.join(timeout=2)
        control.close()
    assert not control._accept_thread.is_alive()
    assert control._connection is None
    connection.close.assert_called_once()
