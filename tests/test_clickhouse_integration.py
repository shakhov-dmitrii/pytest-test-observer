"""Real ClickHouse integration tests (skipped unless PYTEST_OBSERVER_INTEGRATION_URL is set)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from pytest_test_observer import buffer, replay
from pytest_test_observer.events import EVENTS_COLUMN_DEFAULTS
from pytest_test_observer.schema import COLUMN_DEFAULTS


def _result_row(run_id: str, nodeid: str, **overrides: Any) -> dict[str, Any]:
    return {
        **COLUMN_DEFAULTS,
        "record_id": str(uuid.uuid4()),
        "run_id": run_id,
        "execution_id": nodeid,
        "nodeid": nodeid,
        "timestamp": datetime.now(timezone.utc),
        "status": "passed",
        "when_phase": "call",
        "duration": 0.05,
        **overrides,
    }


def test_flush_deduplication(clickhouse_storage: Any) -> None:
    reporter, client, opts = clickhouse_storage
    table = opts["table"]
    run_id = f"run-{uuid.uuid4().hex}"
    nodeid = "tests/test_sample.py::test_flaky"

    setup_0 = _result_row(run_id, nodeid, when_phase="setup", attempt=0, report_order=1)
    call_0 = _result_row(
        run_id,
        nodeid,
        when_phase="call",
        attempt=0,
        report_order=2,
        status="failed",
        error_type="AssertionError",
        error_message="boom",
    )
    teardown_0 = _result_row(run_id, nodeid, when_phase="teardown", attempt=0, report_order=3)
    setup_1 = _result_row(run_id, nodeid, when_phase="setup", attempt=1, report_order=1)
    call_1 = _result_row(run_id, nodeid, when_phase="call", attempt=1, report_order=2)
    teardown_1 = _result_row(run_id, nodeid, when_phase="teardown", attempt=1, report_order=3)

    rows = [setup_0, call_0, teardown_0, setup_1, call_1, teardown_1]
    assert reporter.flush(rows, run_id, buffer_on_failure=False) is True
    # Re-flushing the exact same rows with identical record_ids deduplicates via FINAL
    assert reporter.flush(rows, run_id, buffer_on_failure=False) is True

    current_count = client.query(
        f"SELECT count() FROM {table}_current WHERE run_id = {{run_id:String}}",
        parameters={"run_id": run_id},
    ).result_rows[0][0]
    assert current_count == 6


def test_disk_buffer_and_cli_replay(clickhouse_storage: Any, tmp_path: Path) -> None:
    reporter, client, opts = clickhouse_storage
    table = opts["table"]
    run_id = f"run-{uuid.uuid4().hex}"
    dest = reporter.destination

    res_row = _result_row(run_id, "tests/test_replay.py::test_ok")
    ev_row = {
        **EVENTS_COLUMN_DEFAULTS,
        "record_id": str(uuid.uuid4()),
        "run_id": run_id,
        "execution_id": "tests/test_replay.py::test_ok",
        "nodeid": "tests/test_replay.py::test_ok",
        "timestamp": datetime.now(timezone.utc),
        "seq": 0,
        "event_name": "checkpoint",
        "payload": {"step": "1"},
    }
    res_path = buffer.write_batch(
        [res_row], run_id, kind="results", destination=dest, directory=tmp_path
    )
    ev_path = buffer.write_batch(
        [ev_row], run_id, kind="events", destination=dest, directory=tmp_path
    )

    rc = replay.main(
        [
            "--ch-url",
            opts["url"],
            "--ch-user",
            opts["user"],
            "--ch-password",
            opts["password"],
            str(tmp_path),
        ]
    )
    assert rc == 0
    assert not res_path.exists()
    assert not ev_path.exists()

    assert (
        client.query(
            f"SELECT count() FROM {table}_current WHERE run_id = {{run_id:String}}",
            parameters={"run_id": run_id},
        ).result_rows[0][0]
        == 1
    )
    assert (
        client.query(
            f"SELECT count() FROM {table}_events_current WHERE run_id = {{run_id:String}}",
            parameters={"run_id": run_id},
        ).result_rows[0][0]
        == 1
    )


def test_pytest_lifecycle_delivers_results_and_events(
    pytester: pytest.Pytester, clickhouse_storage: Any
) -> None:
    _, client, opts = clickhouse_storage
    table = opts["table"]
    pytester.makepyfile(
        """
        import pytest

        def test_ok(record_event):
            record_event("phase", {"k": "v"})
            assert True

        @pytest.mark.xfail(reason="expected bug")
        def test_expected_fail():
            assert False
        """
    )
    result = pytester.runpytest_inprocess(
        f"--ch-url={opts['url']}",
        f"--ch-user={opts['user']}",
        f"--ch-password={opts['password']}",
        f"--ch-db={opts['db']}",
        f"--ch-table={table}",
        "--custom-events=true",
    )
    assert result.ret == 0

    statuses = sorted(
        client.query(
            f"SELECT nodeid, status FROM {table}_current WHERE when_phase = 'call'"
        ).result_rows
    )
    assert len(statuses) == 2
    assert statuses[0][1] == "xfail"
    assert statuses[1][1] == "passed"
    assert client.query(f"SELECT count() FROM {table}_events_current").result_rows == [(1,)]
