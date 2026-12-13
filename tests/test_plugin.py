"""Tests for ObserverPlugin configuration, row construction, delivery, and runtime safety."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import FakeClient, read_spooled_rows

from pytest_test_observer import plugin as plugin_module
from pytest_test_observer import reporter as reporter_module
from pytest_test_observer.constants import _CI_PROVIDERS
from pytest_test_observer.plugin import (
    _PLUGIN_STASH_KEY,
    ObserverPlugin,
    _build_row,
    _should_record,
    _worker_id,
    pytest_unconfigure,
)

pytestmark = pytest.mark.usefixtures("isolate_buffer_and_run_id")


def _fake_call_report(**overrides: Any) -> Any:
    return SimpleNamespace(
        **{
            "nodeid": "tests/test_x.py::test_y",
            "when": "call",
            "duration": 0.05,
            "passed": True,
            "failed": False,
            "skipped": False,
            "outcome": "passed",
            **overrides,
        }
    )


def _full_allure_meta() -> dict[str, Any]:
    return {
        "labels": {"feature": ["Auth"], "tag": ["smoke"]},
        "links": [("issue", "https://x/1", "Bug 1")],
        "title": "User login",
        "severity": "critical",
        "allure_id": "TC-101",
    }


def _full_context() -> dict[str, str]:
    return {
        "ci_provider": "github",
        "ci_run_id": "12345",
        "git_commit": "deadbeef",
        "git_branch": "main",
    }


def test_plugin_activation_and_send_from_modes(
    pytester: pytest.Pytester, fake_clients: list[FakeClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    for provider in _CI_PROVIDERS:
        monkeypatch.delenv(provider.sentinel, raising=False)

    pytester.makepyfile("def test_one(): assert True")
    assert pytester.runpytest_inprocess().ret == 0
    assert fake_clients == []

    assert pytester.runpytest_inprocess("--ch-url=localhost:8123", "--ch-send-from=ci").ret == 0
    assert fake_clients == []

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    res = pytester.runpytest_inprocess(
        "--ch-url=localhost:8123", "--ch-send-from=ci", "--ch-table=ci_only"
    )
    res.assert_outcomes(passed=1)
    assert fake_clients[0].inserts[0][0] == "ci_only_v2"


@pytest.mark.parametrize("mode", ["cli_never", "env_off"])
def test_send_from_never_or_off_disables_plugin_with_pyproject_ch_url(
    pytester: pytest.Pytester,
    fake_clients: list[FakeClient],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    pytester.makefile(
        ".toml",
        pyproject='[tool.pytest.ini_options]\nch_url = "localhost:8123"\nch_table = "disabled_t"\n',
    )
    pytester.makepyfile("def test_one(): assert True")
    args = ["--ch-send-from=never"] if mode == "cli_never" else []
    if mode == "env_off":
        monkeypatch.setenv("PYTEST_OBSERVER_CH_SEND_FROM", "OFF")
    result = pytester.runpytest_inprocess(*args)
    result.assert_outcomes(passed=1)
    assert fake_clients == []


@pytest.mark.parametrize(
    "bad_arg",
    [
        "--ch-table=bad-table",
        "--ch-table=suite_events",
        "--ch-db=bad-db",
        "--ch-url=http://user:pass@localhost:8123",
        "--ch-send-from=sometimes",
        "--ch-auto-migrate=maybe",
        "--custom-events=maybe",
        "--observer-batch-size=0",
        "--observer-batch-bytes=-1",
        "--observer-flush-interval=nan",
        "--observer-flush-timeout=0",
    ],
)
def test_invalid_options_rejected_in_pytest_configure(
    pytester: pytest.Pytester, bad_arg: str
) -> None:
    pytester.makepyfile("def test_should_not_run(): assert False")
    args = (
        ["--ch-url=localhost:8123", bad_arg] if not bad_arg.startswith("--ch-url=") else [bad_arg]
    )
    result = pytester.runpytest_inprocess(*args)
    assert result.ret == pytest.ExitCode.USAGE_ERROR


@pytest.mark.parametrize(
    ("when", "failed", "skipped", "expected"),
    [
        ("setup", False, False, True),
        ("call", False, False, True),
        ("teardown", False, False, True),
        ("???", True, False, False),
        ("other", False, False, False),
    ],
)
def test_should_record_matrix(when: str, failed: bool, skipped: bool, expected: bool) -> None:
    report = _fake_call_report(
        when=when, failed=failed, skipped=skipped, passed=not (failed or skipped)
    )
    assert _should_record(report) is expected


def test_worker_id_and_build_row_contracts() -> None:
    assert _worker_id(_fake_call_report()) == "master"
    assert _worker_id(_fake_call_report(worker_id="gw1")) == "gw1"
    gw_report = _fake_call_report(node=SimpleNamespace(gateway=SimpleNamespace(id="gw2")))
    assert _worker_id(gw_report) == "gw2"

    row = _build_row(
        report=_fake_call_report(duration=1.25),
        run_id="run-1",
        markers=["smoke"],
        allure_meta=_full_allure_meta(),
        timing=(1700000000.0, 1700000001.5),
        context=_full_context(),
        attempt=1,
        execution_id="tests/test_x.py::test_y",
        report_order=2,
    )
    assert row["run_id"] == "run-1"
    assert row["attempt"] == 1
    assert row["report_order"] == 2
    assert row["report_kind"] == "phase"
    assert row["started_at"] == 1700000000000
    assert row["finished_at"] == 1700000001500
    assert row["allure_id"] == "TC-101"
    assert row["ci_provider"] == "github"


def test_build_row_guards_invalid_timing_duration_and_surrogates() -> None:
    row = _build_row(
        report=_fake_call_report(nodeid="test_\ud800.py::test_x", duration=-5.0),
        run_id="run-1",
        markers=["m_\ud800"],
        allure_meta={"labels": {"k_\ud800": ["v_\ud800"]}, "links": [("t", "u", "n_\ud800")]},
        timing=(200.0, 100.0),
        context={"git_branch": "feat/\ud800"},
        execution_id="gw0:test_\ud800.py::test_x",
    )
    assert row["duration"] == 0.0
    assert row["started_at"] == 200000
    assert row["finished_at"] == 200000
    assert "\ud800" not in row["execution_id"]
    assert "\ud800" not in row["nodeid"]
    assert "\ud800" not in row["git_branch"]
    assert "\ud800" not in row["markers"][0]


def test_end_to_end_statuses_allure_diagnostics_events_and_junitxml_hygiene(
    pytester: pytest.Pytester, fake_clients: list[FakeClient]
) -> None:
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.smoke
        def test_pass(record_event):
            record_event("step", {"k": "v"})
            assert True

        def test_fail():
            assert 1 == 2, "math broke"

        @pytest.mark.skip(reason="not now")
        def test_skip():
            pass

        @pytest.mark.xfail(reason="known bug")
        def test_xfail():
            assert False

        @pytest.mark.xfail(reason="unexpectedly works")
        def test_xpass():
            assert True
        """
    )
    xml_path = pytester.path / "junit.xml"
    result = pytester.runpytest_inprocess(
        "--ch-url=localhost:8123",
        "--custom-events=true",
        f"--junitxml={xml_path}",
    )
    result.assert_outcomes(passed=1, failed=1, skipped=1, xfailed=1, xpassed=1)

    # JUnit XML must not contain internal _test_observer_* properties
    tree = ET.parse(xml_path)
    for prop in tree.findall(".//property"):
        assert not prop.attrib.get("name", "").startswith("_test_observer_")

    assert len(fake_clients) == 1
    client = fake_clients[0]
    res_inserts = [ins for ins in client.inserts if ins[0] == "pytest_results_v2"]
    ev_inserts = [ins for ins in client.inserts if ins[0] == "pytest_results_events_v2"]
    assert res_inserts and ev_inserts

    cols = res_inserts[0][2]
    rows = [dict(zip(cols, raw, strict=True)) for _, data, _ in res_inserts for raw in data]
    by_test_call = {
        r["nodeid"].split("::")[-1]: r
        for r in rows
        if r["when_phase"] == "call" or (r["when_phase"] == "setup" and r["status"] == "skipped")
    }
    assert by_test_call["test_pass"]["status"] == "passed"
    assert "smoke" in by_test_call["test_pass"]["markers"]
    assert by_test_call["test_fail"]["status"] == "failed"
    assert by_test_call["test_fail"]["error_type"] == "AssertionError"
    assert "math broke" in by_test_call["test_fail"]["error_message"]
    assert by_test_call["test_skip"]["status"] == "skipped"
    assert by_test_call["test_xfail"]["status"] == "xfail"
    assert by_test_call["test_xpass"]["status"] == "xpass"

    ev_cols = ev_inserts[0][2]
    ev_rows = [dict(zip(ev_cols, raw, strict=True)) for _, data, _ in ev_inserts for raw in data]
    assert len(ev_rows) == 1
    assert ev_rows[0]["event_name"] == "step"
    assert ev_rows[0]["payload"] == {"k": "v"}


def test_offline_run_spools_to_disk_and_prints_replay_hint(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reporter_module.ClickHouseReporter, "flush", lambda self, *a, **kw: False)
    monkeypatch.setattr(
        reporter_module.ClickHouseReporter, "flush_events", lambda self, *a, **kw: False
    )
    pytester.makepyfile("def test_ok(): assert True")
    spool = pytester.path / "spool"
    result = pytester.runpytest_inprocess(
        "--ch-url=localhost:8123",
        f"--observer-buffer-dir={spool}",
    )
    result.assert_outcomes(passed=1)
    stdout = result.stdout.str()
    assert "observer: sent=0 pending=3 lost=0" in stdout
    assert "Replay: pytest-test-observer-replay" in stdout
    rows = read_spooled_rows(spool, kind="results")
    assert len(rows) == 3


def test_flush_failures_never_fail_pytest_run(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        reporter_module.clickhouse_connect,
        "get_client",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("network down")),
    )
    pytester.makepyfile("def test_ok(): assert True")
    result = pytester.runpytest_inprocess("--ch-url=localhost:8123", "-W", "error")
    assert result.ret == 0
    result.assert_outcomes(passed=1)


def test_real_clock_immune_to_frozen_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin_module.time, "time", lambda: 0.0)
    now = plugin_module._now_utc()
    assert isinstance(now, datetime)
    assert now.tzinfo == timezone.utc
    assert now.year >= 2020


def test_pytest_unconfigure_closes_delivery_and_unregisters() -> None:
    closed: list[float] = []
    config = SimpleNamespace(
        stash={},
        pluginmanager=SimpleNamespace(
            is_registered=lambda p: True,
            unregister=lambda p: closed.append(-1.0),
        ),
    )
    plugin = SimpleNamespace(delivery=SimpleNamespace(close=lambda t: closed.append(t)))
    config.stash[_PLUGIN_STASH_KEY] = plugin
    pytest_unconfigure(config)  # type: ignore[arg-type]
    assert closed == [0, -1.0]
    assert _PLUGIN_STASH_KEY not in config.stash


def test_rerun_advances_attempt_counter() -> None:
    config = SimpleNamespace(
        option=SimpleNamespace(dist=None), pluginmanager=SimpleNamespace(hasplugin=lambda _: False)
    )
    opts = {
        "ch_url": "localhost:8123",
        "ch_user": "default",
        "ch_password": "",
        "ch_db": "default",
        "ch_table": "t",
        "ch_auto_migrate": "true",
        "custom_events": "false",
        "observer_batch_size": "500",
        "observer_batch_bytes": "8388608",
        "observer_flush_interval": "5",
        "observer_flush_timeout": "10",
        "observer_buffer_dir": None,
    }
    plugin = ObserverPlugin(config, opts)  # type: ignore[arg-type]
    captured: list[dict[str, Any]] = []
    plugin._submit = lambda kind, row: captured.append(row)  # type: ignore[method-assign]

    for when, outcome in (
        ("setup", "passed"),
        ("call", "failed"),
        ("teardown", "passed"),
        ("setup", "passed"),
        ("call", "passed"),
        ("teardown", "passed"),
    ):
        plugin.pytest_runtest_logreport(
            _fake_call_report(
                when=when,
                outcome=outcome,
                passed=outcome == "passed",
                failed=outcome == "failed",
            )
        )
    assert [r["attempt"] for r in captured] == [0, 0, 0, 1, 1, 1]
