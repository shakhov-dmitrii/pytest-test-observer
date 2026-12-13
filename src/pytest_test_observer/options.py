"""CLI / env-var / pyproject.toml-ini option registration and resolution."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest


# (cli_name, ini_name, env_var, default)
OPTION_SPECS: tuple[tuple[str, str, str, str | None], ...] = (
    ("--ch-url", "ch_url", "PYTEST_OBSERVER_CH_URL", None),
    ("--ch-user", "ch_user", "PYTEST_OBSERVER_CH_USER", "default"),
    ("--ch-password", "ch_password", "PYTEST_OBSERVER_CH_PASSWORD", ""),
    ("--ch-db", "ch_db", "PYTEST_OBSERVER_CH_DB", "default"),
    ("--ch-table", "ch_table", "PYTEST_OBSERVER_CH_TABLE", "pytest_results"),
    ("--ch-send-from", "ch_send_from", "PYTEST_OBSERVER_CH_SEND_FROM", "any"),
    ("--ch-auto-migrate", "ch_auto_migrate", "PYTEST_OBSERVER_CH_AUTO_MIGRATE", "true"),
    ("--custom-events", "custom_events", "PYTEST_OBSERVER_CUSTOM_EVENTS", "false"),
    ("--observer-batch-size", "observer_batch_size", "PYTEST_OBSERVER_BATCH_SIZE", "500"),
    ("--observer-batch-bytes", "observer_batch_bytes", "PYTEST_OBSERVER_BATCH_BYTES", "8388608"),
    ("--observer-flush-interval", "observer_flush_interval", "PYTEST_OBSERVER_FLUSH_INTERVAL", "5"),
    ("--observer-flush-timeout", "observer_flush_timeout", "PYTEST_OBSERVER_FLUSH_TIMEOUT", "10"),
    ("--observer-buffer-dir", "observer_buffer_dir", "PYTEST_OBSERVER_BUFFER_DIR", None),
)

_HELP: dict[str, str] = {
    "ch_url": "ClickHouse URL (host, host:port, or http(s)://host:port).",
    "ch_user": "ClickHouse username.",
    "ch_password": "ClickHouse password.",
    "ch_db": "ClickHouse database name.",
    "ch_table": "ClickHouse table name.",
    "ch_send_from": (
        "When to send: 'any' (default: local + CI), 'ci' (skip when no CI env detected), "
        "or 'never'/'off' (disable even if ch_url is set in pyproject.toml)."
    ),
    "ch_auto_migrate": "Auto-add missing columns via ALTER TABLE when the schema drifts forward. true/false (default true).",
    "custom_events": "Enable the record_event fixture and flush events to {table}_events. true/false (default false).",
    "observer_batch_size": "Maximum number of rows per batch.",
    "observer_batch_bytes": "Target maximum serialized batch bytes.",
    "observer_flush_interval": "Maximum interval in seconds between background flushes.",
    "observer_flush_timeout": "Session-end wait budget for network delivery in seconds.",
    "observer_buffer_dir": "Fallback spool directory for failed batches; defaults to XDG cache.",
}


def add_options(parser: pytest.Parser) -> None:
    group = parser.getgroup("test-observer")
    for cli, ini, env, _default in OPTION_SPECS:
        group.addoption(
            cli,
            action="store",
            default=None,
            help=f"{_HELP[ini]} Also: env {env} or `{ini}` in pyproject.toml [tool.pytest.ini_options].",
        )
        parser.addini(ini, _HELP[ini], default=None)


def resolve_options(config: pytest.Config) -> dict[str, str | None]:
    return {
        ini: _resolve_one(config, cli, ini, env, default) for cli, ini, env, default in OPTION_SPECS
    }


def _resolve_one(
    config: pytest.Config,
    cli: str,
    ini: str,
    env: str,
    default: str | None,
) -> str | None:
    cli_value = config.getoption(cli)
    if cli_value is not None:
        return cli_value
    env_value = os.environ.get(env)
    if env_value:
        return env_value
    ini_value = config.getini(ini)
    if ini_value:
        return ini_value
    return default
