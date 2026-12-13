"""Tests for the loadtest verification driver (loadtest/run_loadtest.py)."""

from __future__ import annotations

import copy
import importlib
from pathlib import Path
from typing import Any

import pytest

from pytest_test_observer.schema import COLUMN_DEFAULTS


@pytest.fixture
def load_modules(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    verifier = importlib.import_module("loadtest.run_loadtest")
    suite = importlib.import_module("loadtest.test_load")
    monkeypatch.setattr(suite, "TEST_COUNT", 100)
    return verifier, suite


def _expected_load_reports(suite: Any, worker: str = "master") -> list[dict[str, Any]]:
    """Generate reports using loadtest.test_load._bucket directly instead of duplicating ratios."""
    status_map = {"pass": "passed", "fail": "failed", "skip": "skipped"}
    rows: list[dict[str, Any]] = []
    for index in range(suite.TEST_COUNT):
        bucket = suite._bucket(index)
        phases = [("setup", "broken" if bucket == "broken" else "passed")]
        if bucket != "broken":
            phases.append(("call", status_map[bucket]))
        phases.append(("teardown", "passed"))
        for phase, status in phases:
            rows.append(
                {
                    **copy.deepcopy(COLUMN_DEFAULTS),
                    "run_id": "load-run",
                    "nodeid": f"test_load[{index}]",
                    "when_phase": phase,
                    "status": status,
                    "worker_id": worker,
                }
            )
    return rows


@pytest.mark.parametrize(
    ("defect", "expect_xdist", "expected_match"),
    [
        (None, False, None),
        ("xdist_ok", True, None),
        ("missing_teardown", False, "counts_ok=True, reports_ok=False, workers_ok=True"),
        ("duplicate_setup", False, "counts_ok=True, reports_ok=False, workers_ok=True"),
        ("wrong_status", False, "counts_ok=False"),
        ("unexpected_worker", False, "workers_ok=False"),
        ("missing_xdist_worker", True, "workers_ok=False"),
    ],
)
def test_verify_clickhouse_detects_count_phase_and_worker_defects_on_live_server(
    clickhouse_storage: Any,
    monkeypatch: pytest.MonkeyPatch,
    load_modules: tuple[Any, Any],
    defect: str | None,
    expect_xdist: bool,
    expected_match: str | None,
) -> None:
    reporter, _, _ = clickhouse_storage
    verifier, suite = load_modules
    monkeypatch.setenv("LOADTEST_CH_URL", reporter.url)
    monkeypatch.setenv("PYTEST_OBSERVER_CH_USER", reporter.user)
    monkeypatch.setenv("PYTEST_OBSERVER_CH_PASSWORD", reporter.password)
    monkeypatch.setenv("PYTEST_OBSERVER_CH_DB", reporter.db)

    worker = "gw0" if defect in ("xdist_ok", "unexpected_worker") else "master"
    rows = _expected_load_reports(suite, worker=worker)
    if defect == "missing_teardown":
        rows.pop(2)
    elif defect == "duplicate_setup":
        rows[0] = copy.deepcopy(rows[3])
    elif defect == "wrong_status":
        rows[1]["status"] = "failed"

    assert reporter.flush(rows, "load-run", buffer_on_failure=False)
    if expected_match is None:
        verifier._verify_clickhouse(reporter.table, expect_xdist=expect_xdist)
    else:
        with pytest.raises(AssertionError, match=expected_match):
            verifier._verify_clickhouse(reporter.table, expect_xdist=expect_xdist)


@pytest.mark.parametrize("exit_codes", [(2,), (1, 0), (1, 1, 2)])
def test_load_cli_fails_on_infrastructure_or_changed_pytest_exit(
    monkeypatch: pytest.MonkeyPatch,
    load_modules: tuple[Any, Any],
    exit_codes: tuple[int, ...],
) -> None:
    verifier, _ = load_modules
    codes = iter(exit_codes)
    monkeypatch.setattr(verifier, "_run", lambda *a, **kw: next(codes))
    monkeypatch.setattr(verifier, "_verify_clickhouse", lambda *a, **kw: None)
    with pytest.raises((RuntimeError, AssertionError)):
        verifier.main()


def test_verify_clickhouse_uses_package_test_load_module(
    monkeypatch: pytest.MonkeyPatch,
    load_modules: tuple[Any, Any],
) -> None:
    verifier, _ = load_modules
    queries = iter(
        [
            "100",
            "passed\t85\nfailed\t10\nskipped\t3\nbroken\t2",
            "call\t98\nsetup\t100\nteardown\t100",
            "298\t298",
            "master\t100",
        ]
    )
    monkeypatch.setattr(verifier, "_ch_query", lambda _sql: next(queries))
    verifier._verify_clickhouse("test_table", expect_xdist=False)
