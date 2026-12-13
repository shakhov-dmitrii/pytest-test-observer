from __future__ import annotations

import os
from typing import Any

import pytest

from pytest_test_observer import options


@pytest.fixture(autouse=True)
def _clear_observer_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("PYTEST_OBSERVER_"):
            monkeypatch.delenv(key)


class _FakeConfig:
    def __init__(
        self, *, cli: dict[str, str | None] | None = None, ini: dict[str, str] | None = None
    ) -> None:
        self._cli = cli or {}
        self._ini = ini or {}

    def getoption(self, name: str) -> str | None:
        return self._cli.get(name)

    def getini(self, name: str) -> str | None:
        return self._ini.get(name)


def test_add_options_registers_all_cli_and_ini_specs() -> None:
    cli_added: list[tuple[str, dict[str, Any]]] = []
    ini_added: list[tuple[str, str, Any]] = []

    class FakeGroup:
        def addoption(self, cli: str, **kwargs: Any) -> None:
            cli_added.append((cli, kwargs))

    class FakeParser:
        def getgroup(self, name: str) -> FakeGroup:
            assert name == "test-observer"
            return FakeGroup()

        def addini(self, name: str, help_text: str, default: Any = None) -> None:
            ini_added.append((name, help_text, default))

    assert {ini for _, ini, _, _ in options.OPTION_SPECS} == set(options._HELP)
    options.add_options(FakeParser())  # type: ignore[arg-type]

    assert [cli for cli, _ in cli_added] == [cli for cli, _, _, _ in options.OPTION_SPECS]
    assert [ini for ini, _, _ in ini_added] == [ini for _, ini, _, _ in options.OPTION_SPECS]
    assert all(kwargs["default"] is None for _, kwargs in cli_added)
    assert "never" in options._HELP["ch_send_from"]
    assert "off" in options._HELP["ch_send_from"]


def test_defaults_when_nothing_set() -> None:
    assert options.resolve_options(_FakeConfig()) == {  # type: ignore[arg-type]
        "ch_url": None,
        "ch_user": "default",
        "ch_password": "",
        "ch_db": "default",
        "ch_table": "pytest_results",
        "ch_send_from": "any",
        "ch_auto_migrate": "true",
        "custom_events": "false",
        "observer_batch_size": "500",
        "observer_batch_bytes": "8388608",
        "observer_flush_interval": "5",
        "observer_flush_timeout": "10",
        "observer_buffer_dir": None,
    }


@pytest.mark.parametrize(
    ("cli", "env", "ini", "key", "expected"),
    [
        # INI overrides built-in default
        ({}, {}, {"ch_url": "ini:8123"}, "ch_url", "ini:8123"),
        ({}, {}, {"ch_auto_migrate": "false"}, "ch_auto_migrate", "false"),
        ({}, {}, {"ch_send_from": "ci"}, "ch_send_from", "ci"),
        # Env overrides INI
        (
            {},
            {"PYTEST_OBSERVER_CH_URL": "env:8123"},
            {"ch_url": "ini:8123"},
            "ch_url",
            "env:8123",
        ),
        # CLI overrides Env and INI (including explicit empty CLI value)
        (
            {"--ch-url": "cli:8123"},
            {"PYTEST_OBSERVER_CH_URL": "env:8123"},
            {"ch_url": "ini:8123"},
            "ch_url",
            "cli:8123",
        ),
        (
            {"--ch-password": ""},
            {"PYTEST_OBSERVER_CH_PASSWORD": "secret"},
            {"ch_password": "ini"},
            "ch_password",
            "",
        ),
        # Empty env/ini strings fall through to next non-empty source or default
        (
            {},
            {"PYTEST_OBSERVER_CH_PASSWORD": ""},
            {"ch_password": "from-ini"},
            "ch_password",
            "from-ini",
        ),
        ({}, {"PYTEST_OBSERVER_CH_USER": ""}, {"ch_user": ""}, "ch_user", "default"),
    ],
)
def test_option_precedence_and_empty_fallthrough(
    monkeypatch: pytest.MonkeyPatch,
    cli: dict[str, str | None],
    env: dict[str, str],
    ini: dict[str, str],
    key: str,
    expected: str,
) -> None:
    for env_key, env_val in env.items():
        monkeypatch.setenv(env_key, env_val)
    cfg = _FakeConfig(cli=cli, ini=ini)
    assert options.resolve_options(cfg)[key] == expected  # type: ignore[arg-type]
