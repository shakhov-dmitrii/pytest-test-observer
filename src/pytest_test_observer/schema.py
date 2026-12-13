"""ClickHouse schema definition + diff/migrate helpers."""

from __future__ import annotations

import copy
import re

SCHEMA: tuple = (
    ("record_id", "String"),
    ("run_id", "String"),
    ("execution_id", "String"),
    ("attempt", "UInt32"),
    ("report_order", "UInt64"),
    ("report_kind", "LowCardinality(String)"),
    ("timestamp", "DateTime64(3)"),
    ("started_at", "UInt64"),
    ("finished_at", "UInt64"),
    ("nodeid", "String"),
    ("status", "LowCardinality(String)"),
    ("when_phase", "LowCardinality(String)"),
    ("duration", "Float64"),
    ("error_type", "LowCardinality(String)"),
    ("error_message", "String"),
    ("markers", "Array(String)"),
    ("worker_id", "LowCardinality(String)"),
    ("ci_provider", "LowCardinality(String)"),
    ("ci_run_id", "String"),
    ("git_commit", "String"),
    ("git_branch", "String"),
    ("allure_id", "String"),
    ("allure_title", "String"),
    ("allure_severity", "LowCardinality(String)"),
    ("allure_labels", "Map(String, Array(String))"),
    ("allure_links", "Array(Tuple(String, String, String))"),
)

EXPECTED_SCHEMA: dict = dict(SCHEMA)
COLUMNS: tuple = tuple(name for name, _ in SCHEMA)
OPTIONAL_COLUMNS: frozenset[str] = frozenset(
    {"attempt", "execution_id", "report_order", "report_kind", "error_type", "error_message"}
)


def create_table_sql(schema: tuple[tuple[str, str], ...]) -> str:
    cols = ",\n    ".join(f"{name} {type_}" for name, type_ in schema)
    return (
        f"CREATE TABLE IF NOT EXISTS {{table}} (\n    {cols}\n"
        ") ENGINE = ReplacingMergeTree\n"
        "PARTITION BY toYYYYMM(timestamp)\n"
        "ORDER BY (toStartOfHour(timestamp), run_id, record_id)"
    )


CREATE_TABLE_SQL = create_table_sql(SCHEMA)


class SchemaError(Exception):
    """Raised when the ClickHouse table can't be safely migrated."""


_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_table_name(name: str, *, label: str = "ch_table") -> str:
    """Reject table or database names that aren't plain SQL identifiers."""
    if not _SAFE_IDENT_RE.fullmatch(name or ""):
        raise SchemaError(f"invalid {label} {name!r}: must match [A-Za-z_][A-Za-z0-9_]*")
    return name


def validate_table_base(table: str) -> str:
    """Validate a logical base without confusing it with another base's events."""
    validate_table_name(table)
    if table.endswith("_events"):
        raise SchemaError("invalid ch_table: suffix '_events' is reserved for the events stream")
    return table


def table_exists(client, name: str, *, db: str | None = None, engine: str | None = None) -> bool:
    """Return whether ``name`` exists in ``db`` (or ``currentDatabase()``)."""
    clauses = [
        "database = currentDatabase()" if db is None else "database = {db:String}",
        "name = {name:String}",
    ]
    params: dict[str, str] = {"name": name}
    if db is not None:
        params["db"] = db
    if engine is not None:
        clauses.append("engine = {engine:String}")
        params["engine"] = engine
    result = client.query(
        f"SELECT 1 FROM system.tables WHERE {' AND '.join(clauses)}",
        parameters=params,
    )
    return bool(result.result_rows)


def ensure_view(client, db: str, name: str, select: str, *, auto_migrate: bool = True) -> None:
    """Ensure ``db.name`` exists; when ``auto_migrate`` is enabled, keep it up to date."""
    validate_table_name(db, label="ch_db")
    validate_table_name(name, label="view name")
    if auto_migrate:
        client.command(f"CREATE OR REPLACE VIEW {db}.{name} AS {select}")
        return
    if not table_exists(client, name, db=db, engine="View"):
        raise SchemaError(
            f"ClickHouse view {db}.{name} does not exist and ch_auto_migrate is disabled. "
            f"Enable ch_auto_migrate or apply the view DDL manually:\n"
            f"  CREATE VIEW IF NOT EXISTS {db}.{name} AS {select}"
        )


def ensure_schema(client, table: str, *, auto_migrate: bool, expected: dict | None = None) -> list:
    validate_table_name(table)
    if expected is None:
        expected = EXPECTED_SCHEMA
    actual = _read_actual_columns(client, table)

    type_mismatches = [
        (name, actual[name], expected_type)
        for name, expected_type in expected.items()
        if name in actual and not _types_compatible(actual[name], expected_type)
    ]
    if type_mismatches:
        details = "; ".join(f"{n} has {a!r}, expected {e!r}" for n, a, e in type_mismatches)
        raise SchemaError(
            f"ClickHouse table {table!r} has incompatible column types ({details}). "
            "This requires a manual migration — either DROP and recreate the table "
            "(loses history) or ALTER TABLE MODIFY COLUMN with appropriate care."
        )

    missing = [(name, type_) for name, type_ in expected.items() if name not in actual]
    if not missing:
        return []

    clauses = ", ".join(f"ADD COLUMN IF NOT EXISTS {name} {type_}" for name, type_ in missing)
    sql = f"ALTER TABLE {table} {clauses}"
    if not auto_migrate:
        raise SchemaError(
            f"ClickHouse table {table!r} is missing {len(missing)} column(s) "
            f"and ch_auto_migrate is disabled. Run manually:\n  {sql}"
        )
    client.command(sql)
    return [name for name, _ in missing]


def _read_actual_columns(client, table: str) -> dict:
    result = client.query(
        "SELECT name, type FROM system.columns "
        "WHERE database = currentDatabase() AND table = {table:String}",
        parameters={"table": table},
    )
    return {row[0]: row[1] for row in result.result_rows}


def _types_compatible(actual: str, expected: str) -> bool:
    return _strip_compat_wrappers(actual) == _strip_compat_wrappers(expected)


_WS_RE = re.compile(r"\s+")


def _normalize(t: str) -> str:
    return _WS_RE.sub("", t)


_WRAPPER_RE = re.compile(r"^(?:LowCardinality|Nullable)\((.*)\)$")
_UTC_DT64_RE = re.compile(r"^DateTime64\((\d+),(?:'UTC'|UTC)\)$")


def _strip_compat_wrappers(t: str) -> str:
    t = _normalize(t)
    while (m := _WRAPPER_RE.match(t)) is not None:
        t = m.group(1)
    if (m := _UTC_DT64_RE.match(t)) is not None:
        t = f"DateTime64({m.group(1)})"
    return t


_DEFAULT_FOR_TYPE: dict = {
    "String": "",
    "DateTime64(3)": "1970-01-01T00:00:00.000+00:00",
    "UInt64": 0,
    "UInt32": 0,
    "Float64": 0.0,
    "LowCardinality(String)": "",
    "Array(String)": [],
    "Map(String, Array(String))": {},
    "Map(String, String)": {},
    "Array(Tuple(String, String, String))": [],
}

_DEFAULT_FOR_TYPE_NORM: dict = {_normalize(t): v for t, v in _DEFAULT_FOR_TYPE.items()}


def default_for_type(type_: str):
    try:
        return copy.deepcopy(_DEFAULT_FOR_TYPE_NORM[_normalize(type_)])
    except KeyError:
        raise SchemaError(
            f"No replay default registered for ClickHouse type {type_!r}; "
            f"add it to _DEFAULT_FOR_TYPE in schema.py"
        ) from None


def column_defaults(schema) -> dict:
    """Map of column name -> backfill default for every column in a schema."""
    return {name: default_for_type(type_) for name, type_ in schema}


COLUMN_DEFAULTS: dict = column_defaults(SCHEMA)
