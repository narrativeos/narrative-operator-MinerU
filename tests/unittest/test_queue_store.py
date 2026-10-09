"""Unit tests for mineru.queue.QueueStore."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from mineru.queue import QueueFullError, QueueStore, now_ms
from mineru.queue.types import CANCELED, DONE, FAILED, PENDING, RUNNING


def _store(tmp_path: Path) -> QueueStore:
    return QueueStore(str(tmp_path / "queue.db"))


def _backdate(tmp_path: Path, task_id: str, locked_at: int | None = None, done_at: int | None = None) -> None:
    conn = sqlite3.connect(str(tmp_path / "queue.db"))
    if locked_at is not None:
        conn.execute("UPDATE tasks SET locked_at=? WHERE id=?", (locked_at, task_id))
    if done_at is not None:
        conn.execute("UPDATE tasks SET done_at=? WHERE id=?", (done_at, task_id))
    conn.commit()
    conn.close()


def test_submit_and_get_roundtrip(tmp_path: Path) -> None:
    store = _store(tmp_path)
    task_id = store.submit("demo", {"a": 1, "b": "中文"}, task_id="t1")
    assert task_id == "t1"
    task = store.get("t1")
    assert task is not None
    assert task.status == PENDING
    assert task.type == "demo"
    assert task.payload == {"a": 1, "b": "中文"}
    assert task.result is None
    assert task.locked_at is None


def test_generated_task_id_is_unique(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ids = {store.submit("demo", {}) for _ in range(5)}
    assert len(ids) == 5


def test_submit_rejects_beyond_max_pending(tmp_path: Path) -> None:
    store = QueueStore(str(tmp_path / "queue.db"), max_pending=2)
    store.submit("demo", {})
    store.submit("demo", {})
    with pytest.raises(QueueFullError):
        store.submit("demo", {})
    assert store.counts()[PENDING] == 2


def test_claim_orders_by_priority_then_age(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="low-1", priority=0)
    time.sleep(0.002)
    store.submit("demo", {}, task_id="low-2", priority=0)
    store.submit("demo", {}, task_id="high-1", priority=1)
    first = store.claim("w1")
    second = store.claim("w1")
    third = store.claim("w1")
    assert first is not None and first.id == "high-1"
    assert second is not None and second.id == "low-1"
    assert third is not None and third.id == "low-2"
    assert store.claim("w1") is None


def test_claim_is_exclusive(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="t1")
    first = store.claim("w1")
    assert first is not None
    assert first.status == RUNNING
    assert first.lock_owner == "w1"
    assert first.locked_at is not None
    assert first.started_at is not None
    assert store.claim("w2") is None


def test_claim_skips_terminal_tasks(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="t1")
    store.claim("w1")
    store.complete("t1", {"ok": True})
    assert store.claim("w2") is None


def test_complete_and_fail_write_state(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="ok")
    store.claim("w1")
    store.complete("ok", {"score": 95})
    store.submit("demo", {}, task_id="bad")
    store.claim("w1")
    store.fail("bad", error_code="boom", error_msg="it broke")
    done = store.get("ok")
    assert done is not None
    assert done.status == DONE
    assert done.result == {"score": 95}
    assert done.done_at is not None
    assert done.locked_at is None
    failed = store.get("bad")
    assert failed is not None
    assert failed.status == FAILED
    assert failed.error_code == "boom"
    assert failed.error_msg == "it broke"
    assert failed.result is None


def test_complete_does_not_overwrite_canceled(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="t1")
    store.claim("w1")
    assert store.cancel("t1") is True
    store.complete("t1", {"late": True})
    task = store.get("t1")
    assert task is not None
    assert task.status == CANCELED
    assert task.result is None


def test_cancel_pending_and_terminal(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="pending-one")
    store.claim("w1")
    store.submit("demo", {}, task_id="done-one")
    store.claim("w1")
    store.complete("done-one")
    assert store.cancel("pending-one") is True
    assert store.cancel("done-one") is False
    assert store.cancel("missing") is False


def test_queued_ahead(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="a")
    time.sleep(0.002)
    store.submit("demo", {}, task_id="b")
    time.sleep(0.002)
    store.submit("demo", {}, task_id="c")
    assert store.queued_ahead("a") == 0
    assert store.queued_ahead("b") == 1
    assert store.queued_ahead("c") == 2
    assert store.queued_ahead("missing") == 0


def test_counts(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="a")
    store.claim("w1")
    store.fail("a", error_code="x")
    store.submit("demo", {}, task_id="b")
    assert store.counts() == {PENDING: 1, RUNNING: 0, DONE: 0, FAILED: 1, CANCELED: 0, "total": 2}


def test_cleanup_expires_terminal_tasks(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="old")
    store.claim("w1")
    store.complete("old")
    store.submit("demo", {}, task_id="keep")
    store.claim("w1")
    store.complete("keep")
    _backdate(tmp_path, "old", done_at=now_ms() - 90_000_000)
    assert store.cleanup(ttl_s=86_400) == 1
    assert store.get("old") is None
    assert store.get("keep") is not None


def test_reopen_preserves_data(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {"x": 1}, task_id="t1")
    store.close()
    reopened = _store(tmp_path)
    task = reopened.get("t1")
    assert task is not None
    assert task.payload == {"x": 1}
    assert task.status == PENDING
    assert reopened.counts()["total"] == 1


def test_stale_running_task_is_reclaimed(tmp_path: Path) -> None:
    store = QueueStore(str(tmp_path / "queue.db"), lock_timeout_ms=60_000)
    store.submit("demo", {}, task_id="t1")
    store.claim("w1")
    _backdate(tmp_path, "t1", locked_at=now_ms() - 120_000)
    assert store.reclaim_stale() == 1
    task = store.get("t1")
    assert task is not None
    assert task.status == PENDING
    assert task.locked_at is None
    re_claimed = store.claim("w2")
    assert re_claimed is not None
    assert re_claimed.id == "t1"
    assert re_claimed.lock_owner == "w2"
_CLAIM_SCRIPT = """
import sys

from mineru.queue import QueueStore

store = QueueStore(sys.argv[1])
while True:
    task = store.claim(sys.argv[2])
    if task is None:
        break
    with open(sys.argv[3], "a", encoding="utf-8") as fh:
        fh.write(task.id + "\\n")
"""


def test_multiprocess_claim_is_exclusive(tmp_path: Path) -> None:
    """两个独立进程竞争领取: 每个任务恰好被一个进程领取一次。"""
    db_path = str(tmp_path / "queue.db")
    store = QueueStore(db_path)
    for index in range(6):
        store.submit("demo", {}, task_id=f"t{index}")
    out_a = str(tmp_path / "a.txt")
    out_b = str(tmp_path / "b.txt")
    proc_a = subprocess.Popen([sys.executable, "-c", _CLAIM_SCRIPT, db_path, "proc-a", out_a])
    proc_b = subprocess.Popen([sys.executable, "-c", _CLAIM_SCRIPT, db_path, "proc-b", out_b])
    assert proc_a.wait(timeout=60) == 0
    assert proc_b.wait(timeout=60) == 0
    claimed = [line.strip() for line in (tmp_path / "a.txt").read_text(encoding="utf-8").splitlines()]
    claimed += [line.strip() for line in (tmp_path / "b.txt").read_text(encoding="utf-8").splitlines()]
    assert sorted(claimed) == [f"t{index}" for index in range(6)]



def test_threaded_claims_each_task_wins_once(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.submit("demo", {}, task_id="t1")
    winners: list[str] = []
    lock = threading.Lock()

    def _claim() -> None:
        task = store.claim(f"worker-{threading.get_ident()}")
        if task is not None:
            with lock:
                winners.append(task.id)

    threads = [threading.Thread(target=_claim) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert winners == ["t1"]
