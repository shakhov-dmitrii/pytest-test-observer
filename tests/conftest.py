"""Shared fixtures, test doubles, and ClickHouse/pytester helpers across the suite."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import pytest

from pytest_test_observer import buffer, context
from pytest_test_observer import reporter as reporter_module
from pytest_test_observer.events import EVENTS_SCHEMA
from pytest_test_observer.reporter import ClickHouseReporter
from pytest_test_observer.schema import EXPECTED_SCHEMA

pytest_plugins = ["pytester"]


@pytest.fixture
def xdg_cache_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def isolate_buffer_and_run_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    monkeypatch.setenv("PYTEST_OBSERVER_RUN_ID", "test-run-1")
    return cache_dir


@pytest.fixture
def git_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("git: not found")

    monkeypatch.setattr(context.subprocess, "run", fake_run)


@pytest.fixture
def xdist_test_suite(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.slow
        def test_a():
            assert True

        def test_b():
            assert True

        def test_c():
            raise ValueError("boom")

        @pytest.mark.skip
        def test_d():
            pass
        """
    )
    return pytester


def make_offline_conftest(pytester: pytest.Pytester, extra: str = "") -> None:
    """Stub ClickHouseReporter network flushes inside a pytester workspace."""
    pytester.makeconftest(
        "from pytest_test_observer.reporter import ClickHouseReporter\n"
        "ClickHouseReporter.flush = lambda *args, **kwargs: False\n"
        "ClickHouseReporter.flush_events = lambda *args, **kwargs: False\n" + extra
    )


def read_spooled_rows(directory: Path, kind: str = "results") -> list[dict[str, Any]]:
    """Read all spooled rows of ``kind`` under ``directory`` (excluding quarantine/archive)."""
    rows: list[dict[str, Any]] = []
    if not directory.exists():
        return rows
    for path in sorted(directory.rglob("*.jsonl")):
        if "quarantine" in path.parts or "archive" in path.parts:
            continue
        metadata, batch = buffer.read_batch(path)
        if metadata["kind"] == kind:
            rows.extend(batch)
    return rows


class RecordingReporter:
    """Configurable in-memory Reporter test double for delivery/replay tests."""

    def __init__(
        self,
        *,
        url: str = "localhost:8123",
        db: str = "default",
        table: str = "tests",
        ok: bool = True,
    ) -> None:
        self.url = url
        self.db = db
        self.table = table
        self.ok = ok
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []
        self.results: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.closed = False
        self.last_error: str | None = None
        self.resource_limited = False

    @property
    def destination(self) -> dict[str, str]:
        return {
            "endpoint": buffer.canonical_endpoint(self.url),
            "db": self.db,
            "table": self.table,
        }

    def flush(self, rows: list[dict[str, Any]], run_id: str = "", **kwargs: Any) -> bool:
        batch = list(rows)
        self.calls.append(("results", batch))
        if self.ok:
            self.results.extend(batch)
        return self.ok

    def flush_events(self, rows: list[dict[str, Any]], run_id: str = "", **kwargs: Any) -> bool:
        batch = list(rows)
        self.calls.append(("events", batch))
        if self.ok:
            self.events.extend(batch)
        return self.ok

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def recording_reporter() -> RecordingReporter:
    return RecordingReporter()


class _SchemaQueryResult:
    def __init__(self, rows: list[Any]) -> None:
        self.result_rows = rows


class FakeClient:
    """In-memory ClickHouse client stand-in supporting schema, view, and insert contracts."""

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.inserts: list[tuple[str, list[list[Any]], list[str]]] = []
        self.insert_settings: list[dict[str, Any] | None] = []
        self.insert_return: Any = None
        self.kwargs: dict[str, Any] = {}
        self._views: dict[str, tuple[str, str, str]] = {}
        self._tables: set[str] = set()
        self._columns: dict[str, str] = dict(EXPECTED_SCHEMA)
        self._events_columns: dict[str, str] = dict(EVENTS_SCHEMA)

    def command(self, sql: str) -> None:
        self.commands.append(sql)
        if sql.startswith("CREATE TABLE"):
            tokens = sql.split()
            idx = 5 if tokens[1:4] == ["TABLE", "IF", "NOT"] else 2
            self._tables.add(tokens[idx].rstrip("(").split(".")[-1])
        elif sql.startswith(("CREATE VIEW", "CREATE OR REPLACE VIEW")):
            prefix, select = sql.split(" AS ", 1)
            name = prefix.split()[-1].split(".")[-1]
            self._views[name] = ("View", select, str(uuid.uuid4()))
        elif sql.startswith("EXCHANGE TABLES"):
            left, right = (name.split(".")[-1] for name in (sql.split()[2], sql.split()[4]))
            self._views[left], self._views[right] = self._views[right], self._views[left]
        elif sql.startswith("DROP VIEW"):
            self._views.pop(sql.split()[-1].split(".")[-1], None)
        if "ADD COLUMN IF NOT EXISTS" in sql:
            parts = sql.split(None, 3)
            table_name = parts[2] if len(parts) >= 3 else ""
            target = (
                self._events_columns
                if table_name.endswith(("_events", "_events_v2"))
                else self._columns
            )
            for clause in sql.split("ADD COLUMN IF NOT EXISTS")[1:]:
                part = clause.strip().rstrip(",").strip()
                name, type_ = part.split(maxsplit=1)
                target[name] = type_

    def insert(
        self,
        table: str,
        data: list[list[Any]],
        column_names: list[str],
        settings: dict[str, Any] | None = None,
    ) -> Any:
        self.inserts.append((table, data, list(column_names)))
        self.insert_settings.append(settings)
        return self.insert_return

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _SchemaQueryResult:
        if "formatQuerySingleLine" in sql:
            assert parameters is not None
            return _SchemaQueryResult([(" ".join(parameters["query"].split()),)])
        if "as_select" in sql:
            assert parameters is not None
            return _SchemaQueryResult(
                [(name, *self._views[name]) for name in parameters["names"] if name in self._views]
            )
        if "FROM system.databases" in sql:
            return _SchemaQueryResult([("Atomic",)])
        if "FROM system.tables" in sql:
            params = parameters or {}
            name = params.get("name", "")
            if params.get("engine") == "View":
                return _SchemaQueryResult([(1,)] if name in self._views else [])
            if name and name not in self._tables:
                return _SchemaQueryResult([])
            return _SchemaQueryResult([(1,)])
        table = (parameters or {}).get("table", "")
        if table.endswith(("_events", "_events_v2", "_events_current")) or (
            sql.startswith("DESCRIBE TABLE") and "_events_v2" in sql
        ):
            return _SchemaQueryResult(list(self._events_columns.items()))
        return _SchemaQueryResult(list(self._columns.items()))

    def close(self) -> None:
        pass


@pytest.fixture
def fake_clients(monkeypatch: pytest.MonkeyPatch) -> list[FakeClient]:
    created: list[FakeClient] = []

    def factory(**kwargs: Any) -> FakeClient:
        client = FakeClient()
        client.kwargs = kwargs
        created.append(client)
        return client

    monkeypatch.setattr(reporter_module.clickhouse_connect, "get_client", factory)
    return created


def drop_clickhouse_prefix(client: Any, prefix: str, db: str = "default") -> None:
    """Drop all views and tables matching ``prefix`` in ``db`` without leaking summary views."""
    rows = client.query(
        "SELECT name, engine FROM system.tables "
        "WHERE database = {db:String} AND startsWith(name, {prefix:String})",
        parameters={"db": db, "prefix": prefix},
    ).result_rows
    # Drop views first so dependencies on physical tables are removed cleanly.
    for name, engine in sorted(rows, key=lambda item: item[1] != "View"):
        kind = "VIEW" if engine == "View" else "TABLE"
        client.command(f"DROP {kind} IF EXISTS {db}.{name}")


@pytest.fixture
def clickhouse_storage() -> Any:
    """Provision an isolated ClickHouseReporter + admin client with leak-free prefix teardown."""
    url = os.environ.get("PYTEST_OBSERVER_INTEGRATION_URL")
    if not url:
        pytest.skip("requires PYTEST_OBSERVER_INTEGRATION_URL")
    user = os.environ.get("PYTEST_OBSERVER_INTEGRATION_USER", "default")
    password = os.environ.get("PYTEST_OBSERVER_INTEGRATION_PASSWORD", "")
    db = "default"
    table = f"observer_it_{uuid.uuid4().hex}"
    options = {
        "url": url,
        "user": user,
        "password": password,
        "db": db,
        "table": table,
    }
    reporter = ClickHouseReporter(url=url, user=user, password=password, db=db, table=table)
    admin = ClickHouseReporter(url=url, user=user, password=password, db=db, table=table)
    client = admin._get_client()
    try:
        yield reporter, client, options
    finally:
        reporter.close()
        try:
            drop_clickhouse_prefix(client, options["table"], db=options["db"])
        finally:
            admin.close()
