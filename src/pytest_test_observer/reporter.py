from __future__ import annotations

import json
import math
import os
import time
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from typing import Any, NamedTuple
from urllib.parse import urlparse

import clickhouse_connect

from pytest_test_observer import buffer
from pytest_test_observer.buffer import canonical_endpoint
from pytest_test_observer.events import (
    CREATE_EVENTS_TABLE_SQL,
    EVENTS_COLUMN_DEFAULTS,
    EVENTS_COLUMNS,
    EVENTS_EXPECTED_SCHEMA,
)
from pytest_test_observer.helper import warn
from pytest_test_observer.schema import (
    COLUMN_DEFAULTS,
    COLUMNS,
    CREATE_TABLE_SQL,
    EXPECTED_SCHEMA,
    OPTIONAL_COLUMNS,
    SchemaError,
    ensure_schema,
    ensure_view,
    table_exists,
    validate_table_base,
    validate_table_name,
)

_METRICS_ENV = "PYTEST_OBSERVER_METRICS_FILE"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class _StreamSpec(NamedTuple):
    table_suffix: str
    view_suffix: str
    create_sql: str
    expected_schema: dict[str, str]
    columns: tuple[str, ...]
    defaults: dict[str, Any]


_STREAM_SPECS: dict[str, _StreamSpec] = {
    "results": _StreamSpec(
        "_v2", "_current", CREATE_TABLE_SQL, EXPECTED_SCHEMA, COLUMNS, COLUMN_DEFAULTS
    ),
    "events": _StreamSpec(
        "_events_v2",
        "_events_current",
        CREATE_EVENTS_TABLE_SQL,
        EVENTS_EXPECTED_SCHEMA,
        EVENTS_COLUMNS,
        EVENTS_COLUMN_DEFAULTS,
    ),
}


class ClickHouseReporter:
    """Insert immutable records; read the corresponding *_current FINAL views."""

    def __init__(
        self,
        *,
        url: str,
        user: str,
        password: str,
        db: str,
        table: str,
        auto_migrate: bool = True,
        connect_timeout: float = 5,
        send_receive_timeout: float = 10,
    ):
        self.url = canonical_endpoint(url)
        self.user = user
        self.password = password
        self.db = validate_table_name(db, label="ch_db")
        self.table = validate_table_base(table)
        self.auto_migrate = auto_migrate
        self.connect_timeout = _timeout_seconds(connect_timeout)
        self.send_receive_timeout = _timeout_seconds(send_receive_timeout)
        self._client: Any = None
        self._ready: set[str] = set()
        self.last_error: str | None = None
        self._metrics_totals: dict[str, Any] = {
            "rows": 0,
            "attempted_rows": 0,
            "bytes_written": 0,
            "flush_seconds": 0.0,
            "batches": 0,
            "all_ok": True,
        }

    @property
    def destination(self) -> dict[str, str]:
        return {"endpoint": self.url, "db": self.db, "table": self.table}

    def _get_client(self):
        if self._client is None:
            host, port, secure = parse_url(self.url)
            self._client = clickhouse_connect.get_client(
                host=host,
                port=port,
                username=self.user,
                password=self.password,
                database=self.db,
                secure=secure,
                connect_timeout=self.connect_timeout,
                send_receive_timeout=self.send_receive_timeout,
            )
        return self._client

    def close(self) -> None:
        client, self._client = self._client, None
        self._ready.clear()
        if client is not None:
            with suppress(Exception):
                client.close()

    def _prepare(self, kind: str):
        client = self._get_client()
        spec = _STREAM_SPECS[kind]
        table = f"{self.table}{spec.table_suffix}"
        if kind not in self._ready:
            if not table_exists(client, table):
                create_sql = spec.create_sql.format(table=table)
                if not self.auto_migrate:
                    raise SchemaError(
                        f"ClickHouse table {self.db}.{table} does not exist and ch_auto_migrate is disabled. "
                        f"Enable ch_auto_migrate or apply the table DDL manually:\n  {create_sql}"
                    )
                client.command(create_sql)
            ensure_schema(
                client, table, auto_migrate=self.auto_migrate, expected=spec.expected_schema
            )
            ensure_view(
                client,
                self.db,
                f"{self.table}{spec.view_suffix}",
                f"SELECT * FROM {self.db}.{table} FINAL",
                auto_migrate=self.auto_migrate,
            )
            self._ready.add(kind)
        if kind != "events" and "events" not in self._ready:
            # Grafana queries the companion events view even when custom events are off.
            self._prepare("events")
        return client, table

    def flush(self, rows: list, run_id: str, *, buffer_on_failure: bool = True) -> bool:
        return self._flush(rows, run_id, "results", buffer_on_failure)

    def flush_events(self, rows: list, run_id: str, *, buffer_on_failure: bool = True) -> bool:
        return self._flush(rows, run_id, "events", buffer_on_failure)

    def _flush(self, rows: list, run_id: str, kind: str, buffer_on_failure: bool) -> bool:
        if not rows:
            return True
        self.last_error = None
        start = time.perf_counter()
        bytes_written = 0
        ok = False
        try:
            for row in rows:
                if not row.get("record_id"):
                    row["record_id"] = str(uuid.uuid4())
                uuid.UUID(row["record_id"])
            client, table = self._prepare(kind)
            spec = _STREAM_SPECS[kind]
            data = [
                [_column_value(row, col, spec.defaults) for col in spec.columns] for row in rows
            ]
            summary = client.insert(
                table, data, column_names=list(spec.columns), settings={"wait_for_async_insert": 1}
            )
            bytes_written = _summary_bytes(summary)
            ok = True
        except Exception as exc:
            self.close()
            if isinstance(exc, SchemaError):
                self.last_error = f"SchemaError: {exc}"
                warn(f"[pytest-test-observer] flush {kind} to ClickHouse failed ({exc})")
            else:
                self.last_error = type(exc).__name__
                # Driver error strings can contain URLs, credentials, or row payloads.
                warn(
                    f"[pytest-test-observer] flush {kind} to ClickHouse failed ({type(exc).__name__})"
                )
            if buffer_on_failure:
                try:
                    path = buffer.write_batch(rows, run_id, kind=kind, destination=self.destination)
                    warn(f"[pytest-test-observer] {kind} buffered to {path}")
                except Exception as buffer_exc:
                    warn(
                        f"[pytest-test-observer] {kind} disk buffer also failed "
                        f"({type(buffer_exc).__name__}); {len(rows)} rows lost"
                    )
        finally:
            self._record_metrics(kind, len(rows), bytes_written, time.perf_counter() - start, ok)
        return ok

    def _record_metrics(
        self, kind: str, row_count: int, bytes_written: int, elapsed: float, ok: bool
    ) -> None:
        totals = self._metrics_totals
        totals["rows"] += row_count if ok else 0
        totals["attempted_rows"] += row_count
        totals["bytes_written"] += bytes_written
        totals["flush_seconds"] += elapsed
        totals["batches"] += 1
        totals["all_ok"] = totals["all_ok"] and ok
        _maybe_write_metrics({**totals, "kind": kind, "ok": ok})


def _column_value(row: dict[str, Any], col: str, defaults: dict[str, Any]) -> Any:
    if col == "timestamp":
        return _timestamp_value(row[col])
    if col in OPTIONAL_COLUMNS:
        return row.get(col, defaults[col])
    return row[col]


def _timeout_seconds(value: float) -> int:
    """Coerce timeout to positive integer seconds >= 1 for clickhouse_connect."""
    return max(1, math.ceil(value))


def _timestamp_value(value: Any) -> int:
    """Send exact DateTime64(3) ticks while keeping disk timestamps immutable."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("timestamp requires an explicit timezone")
    elapsed = value.astimezone(timezone.utc) - _EPOCH
    return (elapsed.days * 86400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000


def _summary_bytes(summary) -> int:
    if summary is None:
        return 0
    payload = getattr(summary, "summary", None) or {}
    raw = payload.get("written_bytes") or payload.get("read_bytes") or 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _maybe_write_metrics(metrics: dict) -> None:
    path = os.environ.get(_METRICS_ENV)
    if not path:
        return
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(metrics, f)
    except Exception:
        pass


def parse_url(url: str) -> tuple[str, int, bool]:
    parsed = urlparse(canonical_endpoint(url))
    assert parsed.hostname is not None and parsed.port is not None
    return parsed.hostname, parsed.port, parsed.scheme == "https"
