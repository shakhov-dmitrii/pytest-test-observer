from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import FakeClient

from pytest_test_observer import buffer
from pytest_test_observer import reporter as reporter_module
from pytest_test_observer.reporter import (
    ClickHouseReporter,
    _summary_bytes,
    _timestamp_value,
    parse_url,
)
from pytest_test_observer.schema import COLUMN_DEFAULTS, SchemaError


def _make_reporter(*, auto_migrate: bool = True, **kwargs: Any) -> ClickHouseReporter:
    return ClickHouseReporter(
        url="localhost:8123",
        user="default",
        password="",
        db="default",
        table="t",
        auto_migrate=auto_migrate,
        **kwargs,
    )


def _result(**overrides: Any) -> dict[str, Any]:
    return {
        **COLUMN_DEFAULTS,
        "timestamp": datetime.now(timezone.utc),
        "nodeid": "test_example",
        "run_id": "run",
        **overrides,
    }


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("clickhouse.internal", ("clickhouse.internal", 8123, False)),
        ("localhost", ("localhost", 8123, False)),
        ("localhost:8123", ("localhost", 8123, False)),
        ("ch.internal:9000", ("ch.internal", 9000, False)),
        ("http://localhost:8123", ("localhost", 8123, False)),
        ("http://ch.internal", ("ch.internal", 8123, False)),
        ("https://ch.internal:8443", ("ch.internal", 8443, True)),
        ("https://ch.internal", ("ch.internal", 8443, True)),
    ],
)
def test_parse_url_matrix(url: str, expected: tuple[str, int, bool]) -> None:
    assert parse_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "ftp://host",
        "http://",
        "http://user:secret@host",
        "http://host/path",
        "http://host?token=secret",
        "http://host:0",
        "http://host:99999",
    ],
)
def test_parse_url_rejects_unsupported_or_sensitive_parts(url: str) -> None:
    with pytest.raises(ValueError):
        parse_url(url)


@pytest.mark.parametrize("table", ["bad-name", "suite_events"])
def test_reporter_validates_table_before_connecting(
    table: str, fake_clients: list[FakeClient]
) -> None:
    with pytest.raises(SchemaError):
        ClickHouseReporter(
            url="localhost:8123", user="default", password="", db="default", table=table
        )
    assert fake_clients == []


def test_reporter_validates_db_name_with_ch_db_label(fake_clients: list[FakeClient]) -> None:
    with pytest.raises(SchemaError, match="ch_db"):
        ClickHouseReporter(
            url="localhost:8123", user="default", password="", db="bad-db", table="t"
        )
    assert fake_clients == []


@pytest.mark.parametrize("kind", ["results", "events"])
@pytest.mark.parametrize("buffer_on_failure", [True, False])
def test_flush_failure_buffers_only_when_requested(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    buffer_on_failure: bool,
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(
        reporter_module.clickhouse_connect,
        "get_client",
        lambda **kw: (_ for _ in ()).throw(ConnectionError("clickhouse down")),
    )
    reporter = _make_reporter()
    flush = reporter.flush_events if kind == "events" else reporter.flush
    row = {"event_name": "x"} if kind == "events" else {"nodeid": "t1"}
    assert flush([row], "run-a", buffer_on_failure=buffer_on_failure) is False
    files = list(buffer.buffer_dir().glob("*.jsonl"))
    assert len(files) == int(buffer_on_failure)
    if buffer_on_failure:
        assert buffer.read_batch(files[0])[0]["kind"] == kind


def test_flush_provisions_tables_views_and_waits_for_async_insert(
    fake_clients: list[FakeClient],
) -> None:
    reporter = _make_reporter()
    row = _result()
    assert reporter.flush([row], "r1", buffer_on_failure=False) is True
    assert len(fake_clients) == 1
    client = fake_clients[0]
    assert client.inserts[0][0] == "t_v2"
    assert client.insert_settings[0] == {"wait_for_async_insert": 1}
    assert {"t_v2", "t_events_v2"} <= client._tables
    assert set(client._views) == {"t_current", "t_events_current"}
    # Second flush reuses cached readiness and does no extra DDL
    ddl_count = len(client.commands)
    assert reporter.flush([row], "r1", buffer_on_failure=False) is True
    assert len(client.commands) == ddl_count


def test_flush_clears_cached_client_on_failure_and_redacts_driver_error(
    fake_clients: list[FakeClient], caplog: pytest.LogCaptureFixture
) -> None:
    reporter = _make_reporter()
    assert reporter.flush([_result()], "r1", buffer_on_failure=False) is True

    def _boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("http://user:supersecret@host/db failed")

    fake_clients[0].insert = _boom  # type: ignore[method-assign]
    with caplog.at_level("WARNING", logger="pytest_test_observer"):
        assert reporter.flush([_result()], "r1", buffer_on_failure=False) is False
    assert reporter.last_error == "RuntimeError"
    assert "supersecret" not in caplog.text
    # Next flush creates a fresh client
    assert reporter.flush([_result()], "r1", buffer_on_failure=False) is True
    assert len(fake_clients) == 2


def test_auto_migrate_false_blocks_missing_table_or_view(fake_clients: list[FakeClient]) -> None:
    reporter = _make_reporter(auto_migrate=False)
    assert reporter.flush([_result()], "r1", buffer_on_failure=False) is False
    assert reporter.last_error is not None
    assert "ch_auto_migrate is disabled" in reporter.last_error


def test_least_privilege_user_succeeds_when_tables_and_views_preexist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient()
    client._tables.update({"t_v2", "t_events_v2"})
    for v in ("t_current", "t_events_current"):
        client._views[v] = ("View", "SELECT 1", "id")
    monkeypatch.setattr(reporter_module.clickhouse_connect, "get_client", lambda **kw: client)

    reporter = _make_reporter(auto_migrate=False)
    assert reporter.flush([_result()], "r1", buffer_on_failure=False) is True
    assert client.commands == []


def test_timestamp_value_handles_positive_and_pre_epoch_utc() -> None:
    assert _timestamp_value("1970-01-01T00:00:01.250Z") == 1250
    assert _timestamp_value(datetime(1969, 12, 31, 23, 59, 59, 500000, tzinfo=timezone.utc)) == -500
    with pytest.raises(ValueError, match="timezone"):
        _timestamp_value(datetime(2026, 1, 1, 0, 0, 0))


def test_reporter_clamps_subsecond_timeouts(fake_clients: list[FakeClient]) -> None:
    reporter = _make_reporter(connect_timeout=0.1, send_receive_timeout=0.2)
    assert reporter.flush([_result()], "r1", buffer_on_failure=False) is True
    assert fake_clients[0].kwargs["connect_timeout"] == 1
    assert fake_clients[0].kwargs["send_receive_timeout"] == 1


def test_summary_bytes_and_metrics_file(
    tmp_path: Path, fake_clients: list[FakeClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    metrics_path = tmp_path / "metrics.json"
    monkeypatch.setenv("PYTEST_OBSERVER_METRICS_FILE", str(metrics_path))
    assert _summary_bytes(None) == 0
    assert _summary_bytes(SimpleNamespace(summary={"written_bytes": "42"})) == 42

    reporter = _make_reporter()
    assert reporter.flush([_result()], "r1", buffer_on_failure=False) is True
    data = json.loads(metrics_path.read_text(encoding="utf-8"))
    assert data["rows"] == 1
    assert data["batches"] == 1
    assert data["all_ok"] is True
