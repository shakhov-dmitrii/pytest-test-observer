from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from pytest_test_observer.events import (
    CREATE_EVENTS_TABLE_SQL,
    EVENTS_COLUMNS,
    EVENTS_EXPECTED_SCHEMA,
    EVENTS_SCHEMA,
)
from pytest_test_observer.schema import (
    COLUMN_DEFAULTS,
    COLUMNS,
    CREATE_TABLE_SQL,
    EXPECTED_SCHEMA,
    OPTIONAL_COLUMNS,
    SCHEMA,
    SchemaError,
    default_for_type,
    ensure_schema,
    ensure_view,
    table_exists,
    validate_table_base,
    validate_table_name,
)


class _ColumnClient:
    def __init__(self, columns: dict[str, str]) -> None:
        self._columns = dict(columns)
        self.commands: list[str] = []
        self.queries: list[tuple[str, Any]] = []

    def query(self, sql: str, parameters: Any = None) -> SimpleNamespace:
        self.queries.append((sql, parameters))
        return SimpleNamespace(result_rows=list(self._columns.items()))

    def command(self, sql: str) -> None:
        self.commands.append(sql)
        if "ADD COLUMN IF NOT EXISTS" in sql:
            for clause in sql.split("ADD COLUMN IF NOT EXISTS")[1:]:
                part = clause.strip().rstrip(",").strip()
                name, type_ = part.split(maxsplit=1)
                self._columns[name] = type_


def test_results_and_events_schema_definitions() -> None:
    assert tuple(name for name, _ in SCHEMA) == COLUMNS
    assert set(EXPECTED_SCHEMA) == set(COLUMNS)
    for name, type_ in SCHEMA:
        assert f"{name} {type_}" in CREATE_TABLE_SQL
    assert "PARTITION BY toYYYYMM(timestamp)" in CREATE_TABLE_SQL
    assert "ORDER BY (toStartOfHour(timestamp), run_id, record_id)" in CREATE_TABLE_SQL

    assert tuple(name for name, _ in EVENTS_SCHEMA) == EVENTS_COLUMNS
    assert EVENTS_EXPECTED_SCHEMA["payload"] == "Map(String, String)"
    assert EVENTS_EXPECTED_SCHEMA["event_name"] == "LowCardinality(String)"
    for name, type_ in EVENTS_SCHEMA:
        assert f"{name} {type_}" in CREATE_EVENTS_TABLE_SQL
    assert "PARTITION BY toYYYYMM(timestamp)" in CREATE_EVENTS_TABLE_SQL
    assert "ORDER BY (toStartOfHour(timestamp), run_id, record_id)" in CREATE_EVENTS_TABLE_SQL


def test_default_for_type_raises_on_unregistered_clickhouse_type() -> None:
    with pytest.raises(SchemaError, match="No replay default registered"):
        default_for_type("UUID")


def test_optional_columns_are_in_schema_with_immutable_defaults() -> None:
    assert OPTIONAL_COLUMNS.issubset(EXPECTED_SCHEMA)
    for col in OPTIONAL_COLUMNS:
        default = COLUMN_DEFAULTS[col]
        assert isinstance(default, (int, str)) and not isinstance(default, bool)


@pytest.mark.parametrize(
    "ch_type",
    [
        "Array(String)",
        "Map(String, String)",
        "Map(String, Array(String))",
        "Array(Tuple(String, String, String))",
    ],
)
def test_default_for_type_returns_fresh_copies(ch_type: str) -> None:
    first = default_for_type(ch_type)
    second = default_for_type(ch_type)
    assert first == second
    assert first is not second


def test_ensure_schema_validates_table_name() -> None:
    client = _ColumnClient(dict(EXPECTED_SCHEMA))
    with pytest.raises(SchemaError, match="ch_table"):
        ensure_schema(client, "bad; DROP TABLE x", auto_migrate=True)
    assert client.queries == []
    assert client.commands == []


def test_ensure_schema_no_op_and_wrapper_whitespace_compatibility() -> None:
    actual = dict(EXPECTED_SCHEMA)
    actual["status"] = "String"
    actual["worker_id"] = "Nullable(String)"
    actual["allure_labels"] = "Map(String,Array(String))"
    actual["future_extra_column"] = "String"
    client = _ColumnClient(actual)

    assert ensure_schema(client, "pytest_results_v2", auto_migrate=True) == []
    assert client.commands == []


def test_ensure_schema_auto_migrates_or_reports_missing_columns() -> None:
    partial = {k: v for k, v in EXPECTED_SCHEMA.items() if k not in ("error_type", "error_message")}
    client = _ColumnClient(partial)
    with pytest.raises(SchemaError, match="ch_auto_migrate is disabled"):
        ensure_schema(client, "pytest_results_v2", auto_migrate=False)
    assert client.commands == []

    added = ensure_schema(client, "pytest_results_v2", auto_migrate=True)
    assert added == ["error_type", "error_message"]
    assert len(client.commands) == 1
    assert "ADD COLUMN IF NOT EXISTS error_type" in client.commands[0]
    assert "ADD COLUMN IF NOT EXISTS error_message" in client.commands[0]


def test_ensure_schema_raises_on_incompatible_column_type() -> None:
    bad = dict(EXPECTED_SCHEMA)
    bad["duration"] = "String"
    client = _ColumnClient(bad)
    with pytest.raises(SchemaError, match="incompatible column types"):
        ensure_schema(client, "pytest_results_v2", auto_migrate=True)


@pytest.mark.parametrize(
    "timestamp_type", ["DateTime64(3)", "DateTime64(3, 'UTC')", "DateTime64(3, UTC)"]
)
def test_ensure_schema_accepts_utc_datetime64_variants(timestamp_type: str) -> None:
    actual = dict(EXPECTED_SCHEMA)
    actual["timestamp"] = timestamp_type
    client = _ColumnClient(actual)
    assert ensure_schema(client, "pytest_results_v2", auto_migrate=True) == []


@pytest.mark.parametrize("timestamp_type", ["DateTime64(6)", "DateTime64(3, 'Europe/Berlin')"])
def test_ensure_schema_rejects_non_utc_or_different_precision_datetime64(
    timestamp_type: str,
) -> None:
    actual = dict(EXPECTED_SCHEMA)
    actual["timestamp"] = timestamp_type
    client = _ColumnClient(actual)
    with pytest.raises(SchemaError, match="incompatible column types"):
        ensure_schema(client, "pytest_results_v2", auto_migrate=True)


@pytest.mark.parametrize("name", ["pytest_results", "_private", "Table123"])
def test_validate_table_name_accepts_plain_identifiers(name: str) -> None:
    assert validate_table_name(name) == name


@pytest.mark.parametrize("bad", ["", "1bad", "bad-name", "db.table", "bad; DROP"])
def test_validate_table_name_rejects_unsafe_identifiers(bad: str) -> None:
    with pytest.raises(SchemaError):
        validate_table_name(bad)


def test_validate_table_base_reserves_events_suffix() -> None:
    assert validate_table_base("suite_results") == "suite_results"
    with pytest.raises(SchemaError, match="reserved"):
        validate_table_base("suite_events")


def test_table_exists() -> None:
    client = SimpleNamespace(query=lambda sql, parameters=None: SimpleNamespace(result_rows=[(1,)]))
    assert table_exists(client, "t") is True
    empty_client = SimpleNamespace(
        query=lambda sql, parameters=None: SimpleNamespace(result_rows=[])
    )
    assert table_exists(empty_client, "t") is False


def test_ensure_view_auto_migrate_replaces_view() -> None:
    client = MagicMock()
    ensure_view(client, "default", "t_current", "SELECT 1", auto_migrate=True)
    client.command.assert_called_once_with("CREATE OR REPLACE VIEW default.t_current AS SELECT 1")


def test_ensure_view_no_auto_migrate_allows_existing_and_rejects_missing() -> None:
    client = MagicMock()
    client.query.return_value.result_rows = [(1,)]
    ensure_view(client, "default", "t_current", "SELECT 1", auto_migrate=False)
    client.command.assert_not_called()

    client.query.return_value.result_rows = []
    with pytest.raises(SchemaError, match="does not exist and ch_auto_migrate is disabled"):
        ensure_view(client, "default", "t_current", "SELECT 1", auto_migrate=False)


def test_ensure_view_rejects_bad_identifiers() -> None:
    client = MagicMock()
    with pytest.raises(SchemaError):
        ensure_view(client, "bad-db", "t_current", "SELECT 1")
    with pytest.raises(SchemaError):
        ensure_view(client, "default", "bad-view", "SELECT 1")
