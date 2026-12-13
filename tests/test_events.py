"""Tests for the record_event fixture and event collection lifecycle."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import FakeClient, read_spooled_rows

from pytest_test_observer import reporter as reporter_module
from pytest_test_observer.events import EVENTS_COLUMNS

pytestmark = pytest.mark.usefixtures("isolate_buffer_and_run_id")


def test_record_event_inactive_noop_and_strict_validation(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        """
        import pytest

        def test_with_events(record_event):
            record_event("cache_miss", {"key": "user:42"})
            record_event("\\ud800", {"k": "\\udfff"})
            for name, payload in [(123, {}), ("bad", ["not-a-dict"]), ("bad", {1: "v"}), ("bad", {"count": 42})]:
                with pytest.raises(TypeError):
                    record_event(name, payload)
        """
    )
    result = pytester.runpytest_inprocess()
    result.assert_outcomes(passed=1)


def test_events_harvested_across_phases_with_snapshot_isolation(
    pytester: pytest.Pytester, fake_clients: list[FakeClient]
) -> None:
    pytester.makepyfile(
        """
        import pytest

        @pytest.fixture
        def emits(record_event):
            record_event("setup", {"phase": "setup"})
            yield
            record_event("teardown", {"phase": "teardown"})

        def test_phases(emits, record_event):
            mutable = {"step": "1"}
            record_event("call", mutable)
            mutable["step"] = "mutated"
            record_event("call", {"step": "2"})
        """
    )
    result = pytester.runpytest_inprocess(
        "--ch-url=localhost:8123", "--ch-table=myresults", "--custom-events=true"
    )
    result.assert_outcomes(passed=1)

    client = fake_clients[0]
    assert any("CREATE TABLE IF NOT EXISTS myresults_events_v2" in c for c in client.commands)
    event_inserts = [
        (data, cols) for table, data, cols in client.inserts if table == "myresults_events_v2"
    ]
    assert len(event_inserts) == 1
    data, cols = event_inserts[0]
    assert cols == list(EVENTS_COLUMNS)
    events = sorted((dict(zip(cols, row, strict=True)) for row in data), key=lambda r: r["seq"])
    assert [(e["event_name"], e["seq"], e["attempt"], e["payload"]) for e in events] == [
        ("setup", 0, 0, {"phase": "setup"}),
        ("call", 1, 0, {"step": "1"}),
        ("call", 2, 0, {"step": "2"}),
        ("teardown", 3, 0, {"phase": "teardown"}),
    ]
    assert all(e["run_id"] == "test-run-1" and "test_phases" in e["nodeid"] for e in events)


def test_events_preserved_on_setup_and_call_failures(
    pytester: pytest.Pytester, fake_clients: list[FakeClient]
) -> None:
    pytester.makepyfile(
        """
        import pytest

        @pytest.fixture
        def broken_fixture(record_event):
            record_event("setup_before_boom", {"ok": "1"})
            raise RuntimeError("fixture boom")

        def test_setup_boom(broken_fixture):
            pass

        def test_call_fail(record_event):
            record_event("before_assert", {"value": "42"})
            assert False
        """
    )
    result = pytester.runpytest_inprocess(
        "--ch-url=localhost:8123", "--ch-table=t", "--custom-events=true"
    )
    result.assert_outcomes(failed=1, errors=1)

    events = [
        dict(zip(cols, row, strict=True))
        for table, rows, cols in fake_clients[0].inserts
        if table == "t_events_v2"
        for row in rows
    ]
    assert {e["event_name"] for e in events} == {"setup_before_boom", "before_assert"}


@pytest.mark.parametrize("source", ["default", "cli", "env"])
def test_custom_events_disabled_skips_event_inserts(
    pytester: pytest.Pytester,
    fake_clients: list[FakeClient],
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    if source in ("cli", "env"):
        # Enable in INI first so CLI/env "false" genuinely overrides an enabled setting.
        pytester.makeini("[pytest]\ncustom_events = true\n")
    if source == "env":
        monkeypatch.setenv("PYTEST_OBSERVER_CUSTOM_EVENTS", "false")
    pytester.makepyfile(
        """
        def test_ignored(record_event):
            record_event("ignored", {"k": "v"})
        """
    )
    args = ["--ch-url=localhost:8123", "--ch-table=t"]
    if source == "cli":
        args.append("--custom-events=false")
    result = pytester.runpytest_inprocess(*args)
    result.assert_outcomes(passed=1)
    assert [table for table, _, _ in fake_clients[0].inserts] == ["t_v2"]


def test_events_buffered_to_disk_when_clickhouse_down(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, isolate_buffer_and_run_id: Path
) -> None:
    monkeypatch.setattr(
        reporter_module.clickhouse_connect,
        "get_client",
        lambda **kw: (_ for _ in ()).throw(ConnectionError("clickhouse down")),
    )
    pytester.makepyfile(
        """
        def test_a(record_event):
            record_event("hit", {"cache": "yes"})
        """
    )
    result = pytester.runpytest_inprocess("--ch-url=localhost:8123", "--custom-events=true")
    assert result.ret == 0

    spool = isolate_buffer_and_run_id / "pytest-test-observer"
    results = read_spooled_rows(spool, "results")
    events = read_spooled_rows(spool, "events")
    assert len(results) == 3
    assert len(events) == 1
    assert events[0]["event_name"] == "hit"
    assert events[0]["payload"] == {"cache": "yes"}
    assert events[0]["run_id"] == "test-run-1"
    assert events[0]["record_id"] not in {r["record_id"] for r in results}


def test_events_sanitize_surrogates(
    pytester: pytest.Pytester, fake_clients: list[FakeClient]
) -> None:
    pytester.makepyfile(
        """
        def test_surrogates(record_event):
            record_event("ev_\\ud800", {"k_\\ud800": "v_\\udfff"})
        """
    )
    result = pytester.runpytest_inprocess(
        "--ch-url=localhost:8123", "--ch-table=t", "--custom-events=true"
    )
    result.assert_outcomes(passed=1)

    events = [
        dict(zip(cols, row, strict=True))
        for table, rows, cols in fake_clients[0].inserts
        if table == "t_events_v2"
        for row in rows
    ]
    assert len(events) == 1
    assert events[0]["event_name"] == "ev_?"
    assert events[0]["payload"] == {"k_?": "v_?"}
