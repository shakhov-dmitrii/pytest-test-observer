from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from pytest_test_observer import buffer
from pytest_test_observer.delivery import Delivery


class _FakeReporter:
    def __init__(self, *, ok: bool = True, delay: float = 0.0, raise_exc: Exception | None = None):
        self.url = "http://localhost:8123"
        self.db = "default"
        self.table = "pytest_results"
        self.ok = ok
        self.delay = delay
        self.raise_exc = raise_exc
        self.last_error: str | None = None if ok else "ConnectionError"
        self.results_batches: list[list[dict]] = []
        self.events_batches: list[list[dict]] = []
        self.closed = False
        self._lock = threading.Lock()

    def flush(self, rows: list[dict], run_id: str, *, buffer_on_failure: bool = True) -> bool:
        assert buffer_on_failure is False
        if self.delay:
            time.sleep(self.delay)
        if self.raise_exc is not None:
            raise self.raise_exc
        with self._lock:
            self.results_batches.append(list(rows))
        return self.ok

    def flush_events(
        self, rows: list[dict], run_id: str, *, buffer_on_failure: bool = True
    ) -> bool:
        assert buffer_on_failure is False
        if self.delay:
            time.sleep(self.delay)
        if self.raise_exc is not None:
            raise self.raise_exc
        with self._lock:
            self.events_batches.append(list(rows))
        return self.ok

    def close(self) -> None:
        self.closed = True


def _row(i: int = 0) -> dict:
    return {"run_id": "run-1", "nodeid": f"test_a.py::test_{i}", "status": "passed"}


def test_delivery_batches_and_flushes_results_and_events(tmp_path: Path) -> None:
    reporter = _FakeReporter(ok=True)
    delivery = Delivery(reporter, "run-1", batch_size=2, interval=5.0, directory=tmp_path)
    for i in range(5):
        delivery.add("results", _row(i))
    delivery.add_many("events", [{"event_name": "step", "seq": 0, "payload": {}}])
    delivery.close(timeout=5.0)

    assert delivery.sent == 6
    assert delivery.pending_rows() == 0
    assert delivery.lost == 0
    assert reporter.closed is True
    assert sum(len(b) for b in reporter.results_batches) == 5
    assert sum(len(b) for b in reporter.events_batches) == 1
    assert not delivery.directory.exists()
    assert "sent=6 pending=0 lost=0 run_id=run-1" in delivery.summary()


def test_delivery_spools_to_disk_on_flush_failure(tmp_path: Path) -> None:
    reporter = _FakeReporter(ok=False)
    delivery = Delivery(reporter, "run-1", batch_size=10, interval=5.0, directory=tmp_path)
    delivery.add("results", _row(1))
    delivery.add("results", _row(2))
    delivery.close(timeout=5.0)

    assert delivery.sent == 0
    assert delivery.pending_rows() == 2
    assert delivery.lost == 0
    assert delivery.last_error == "ConnectionError"
    files = list(delivery.directory.glob("*.jsonl"))
    assert len(files) == 1
    meta, rows = buffer.read_batch(files[0])
    assert meta["kind"] == "results"
    assert len(rows) == 2
    assert f"buffer={delivery.directory}" in delivery.summary()


def test_delivery_spools_to_disk_on_reporter_exception(tmp_path: Path) -> None:
    reporter = _FakeReporter(raise_exc=RuntimeError("boom"))
    delivery = Delivery(reporter, "run-1", batch_size=10, interval=5.0, directory=tmp_path)
    delivery.add("results", _row(1))
    delivery.close(timeout=5.0)

    assert delivery.sent == 0
    assert delivery.pending_rows() == 1
    assert delivery.last_error == "sender failed (RuntimeError)"


def test_delivery_timeout_spools_remaining_queued_batches(tmp_path: Path) -> None:
    reporter = _FakeReporter(ok=True, delay=0.3)
    delivery = Delivery(reporter, "run-1", batch_size=1, interval=5.0, directory=tmp_path)
    delivery.add("results", _row(1))
    delivery.add("results", _row(2))
    delivery.add("results", _row(3))
    delivery.close(timeout=0.01)

    assert delivery.sent + delivery.pending_rows() >= 2
    assert delivery.lost == 0


def test_delivery_handles_closed_and_unserializable_rows(tmp_path: Path) -> None:
    reporter = _FakeReporter(ok=True)
    delivery = Delivery(reporter, "run-1", batch_size=10, interval=5.0, directory=tmp_path)
    delivery.add("results", {"bad": object()})
    assert delivery.lost == 1
    delivery.close(timeout=5.0)
    delivery.add("results", _row(1))
    assert delivery.lost == 2


def test_delivery_counts_lost_if_disk_spool_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reporter = _FakeReporter(ok=False)

    def _boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(buffer, "write_batch", _boom)
    delivery = Delivery(reporter, "run-1", batch_size=10, interval=5.0, directory=tmp_path)
    delivery.add("results", _row(1))
    delivery.close(timeout=5.0)

    assert delivery.lost == 1
    assert delivery.pending_rows() == 0
    assert delivery.last_error == "disk buffer failed (OSError)"
