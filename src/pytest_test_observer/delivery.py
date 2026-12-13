"""In-memory batching with a background sender and disk spool fallback on failure."""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from contextlib import suppress
from pathlib import Path

from pytest_test_observer import buffer
from pytest_test_observer.helper import warn

_real_monotonic = time.monotonic


class Delivery:
    def __init__(
        self,
        reporter,
        run_id: str,
        *,
        batch_size: int = 500,
        batch_bytes: int = 8 * 1024 * 1024,
        interval: float = 5.0,
        directory: Path | None = None,
    ):
        self.reporter = reporter
        self.run_id = run_id
        self.batch_size = batch_size
        self.batch_bytes = batch_bytes
        self.interval = interval
        self.directory = (
            directory or buffer.buffer_dir()
        ).expanduser().resolve() / f"session-{uuid.uuid4()}"
        self.destination = {
            "endpoint": buffer.canonical_endpoint(reporter.url),
            "db": reporter.db,
            "table": reporter.table,
        }
        self._lock = threading.RLock()
        self._pending: dict[str, list[dict]] = {"results": [], "events": []}
        self._bytes = 0
        self._first_pending = 0.0
        self._queue: deque[tuple[str, list[dict]]] = deque()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._closed = False
        self.sent = 0
        self.buffered = 0
        self.lost = 0
        self.last_error: str | None = None
        self._sender = threading.Thread(
            target=self._send_loop, daemon=True, name="test-observer-sender"
        )
        self._sender.start()

    def add(self, kind: str, row: dict) -> None:
        self.add_many(kind, [row])

    def add_many(self, kind: str, rows: list[dict]) -> None:
        if not rows:
            return
        with self._lock:
            if self._closed:
                self.lost += len(rows)
                warn(f"[pytest-test-observer] delivery already closed; {len(rows)} rows lost")
                return
            for row in rows:
                row.setdefault("record_id", str(uuid.uuid4()))
                try:
                    size = len(buffer._json_line(row))
                except Exception:
                    self.lost += 1
                    warn("[pytest-test-observer] cannot serialize telemetry; 1 row lost")
                    continue
                if self._bytes and self._bytes + size > self.batch_bytes:
                    self._enqueue_pending()
                if not self._first_pending:
                    self._first_pending = _real_monotonic()
                self._pending[kind].append(row)
                self._bytes += size
                if (
                    sum(len(v) for v in self._pending.values()) >= self.batch_size
                    or self._bytes >= self.batch_bytes
                ):
                    self._enqueue_pending()

    def _enqueue_pending(self) -> None:
        enqueued = False
        for kind in ("results", "events"):
            rows = self._pending[kind]
            if rows:
                self._queue.append((kind, list(rows)))
                rows.clear()
                enqueued = True
        self._bytes = 0
        self._first_pending = 0.0
        if enqueued:
            self._wake.set()

    def _pop_batch(self) -> tuple[str, list[dict]] | None:
        with self._lock:
            if self._queue:
                return self._queue.popleft()
            if self._first_pending and (
                self._stop.is_set() or _real_monotonic() - self._first_pending >= self.interval
            ):
                self._enqueue_pending()
                if self._queue:
                    return self._queue.popleft()
        return None

    def _spool_to_disk(self, kind: str, rows: list[dict]) -> None:
        if not rows:
            return
        try:
            buffer.write_batch(
                rows,
                self.run_id,
                kind=kind,
                destination=self.destination,
                directory=self.directory,
            )
        except Exception as exc:
            with self._lock:
                self.lost += len(rows)
                self.last_error = f"disk buffer failed ({type(exc).__name__})"
            warn(
                f"[pytest-test-observer] disk buffer failed ({type(exc).__name__}); "
                f"{len(rows)} rows lost"
            )
        else:
            with self._lock:
                self.buffered += len(rows)

    def _send_batch(self, kind: str, rows: list[dict]) -> bool:
        flush = self.reporter.flush if kind == "results" else self.reporter.flush_events
        try:
            ok = bool(flush(rows, self.run_id, buffer_on_failure=False))
        except Exception as exc:
            with self._lock:
                self.last_error = f"sender failed ({type(exc).__name__})"
            warn(
                f"[pytest-test-observer] {kind} sender failed ({type(exc).__name__}); "
                "batch spooled to disk for replay"
            )
            self._spool_to_disk(kind, rows)
            return False
        if ok:
            with self._lock:
                self.sent += len(rows)
                if self.buffered == 0 and self.lost == 0:
                    self.last_error = None
            return True
        with self._lock:
            self.last_error = getattr(self.reporter, "last_error", None) or f"{kind} flush failed"
        self._spool_to_disk(kind, rows)
        return False

    def _send_loop(self) -> None:
        try:
            while True:
                batch = self._pop_batch()
                if batch is not None:
                    self._send_batch(*batch)
                    continue
                if self._stop.is_set():
                    break
                self._wake.wait(min(self.interval, 0.5))
                self._wake.clear()
        finally:
            with suppress(Exception):
                self.reporter.close()

    def close(self, timeout: float) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._enqueue_pending()
            self._stop.set()
            self._wake.set()
        self._sender.join(max(0.0, timeout))
        if self._sender.is_alive():
            warn(
                "[pytest-test-observer] sender timed out; remaining batches spooled to disk for replay"
            )
        # Drain anything still sitting in memory to disk so no rows are lost.
        remaining: list[tuple[str, list[dict]]] = []
        with self._lock:
            self._enqueue_pending()
            while self._queue:
                remaining.append(self._queue.popleft())
        for kind, rows in remaining:
            self._spool_to_disk(kind, rows)

    def pending_rows(self) -> int:
        with self._lock:
            return self.buffered

    def summary(self) -> str:
        with self._lock:
            pending = self.buffered
            parts = [
                f"observer: sent={self.sent}",
                f"pending={pending}",
                f"lost={self.lost}",
                f"run_id={self.run_id}",
            ]
            if pending > 0:
                parts.append(f"buffer={self.directory}")
            return " ".join(parts)
