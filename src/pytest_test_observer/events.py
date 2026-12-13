"""Schema and input validation for the per-test events table ({table}_events)."""

from __future__ import annotations

from pytest_test_observer.schema import column_defaults, create_table_sql

EVENTS_SCHEMA: tuple = (
    ("record_id", "String"),
    ("run_id", "String"),
    ("execution_id", "String"),
    ("attempt", "UInt32"),
    ("nodeid", "String"),
    ("timestamp", "DateTime64(3)"),
    ("seq", "UInt32"),
    ("event_name", "LowCardinality(String)"),
    ("payload", "Map(String, String)"),
)

EVENTS_COLUMNS: tuple = tuple(name for name, _ in EVENTS_SCHEMA)
EVENTS_EXPECTED_SCHEMA: dict = dict(EVENTS_SCHEMA)
EVENTS_COLUMN_DEFAULTS: dict = column_defaults(EVENTS_SCHEMA)


CREATE_EVENTS_TABLE_SQL = create_table_sql(EVENTS_SCHEMA)


def validate_event_input(name: object, payload: object = None) -> None:
    if not isinstance(name, str):
        raise TypeError("record_event() name must be str")
    if payload is None:
        return
    if not isinstance(payload, dict):
        raise TypeError("record_event() payload must be a dict of str keys and values")
    for key, value in payload.items():
        if not isinstance(key, str):
            raise TypeError("record_event() payload keys must be str")
        if not isinstance(value, str):
            raise TypeError("record_event() payload values must be str")
