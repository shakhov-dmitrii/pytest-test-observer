from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pytest_test_observer import reports
from pytest_test_observer.reports import is_worker_crash


@pytest.mark.parametrize(
    ("report_attrs", "wasxfail_kw", "expected"),
    [
        (
            {
                "passed": True,
                "failed": False,
                "skipped": False,
                "when": "call",
                "outcome": "passed",
            },
            None,
            "passed",
        ),
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "call",
                "outcome": "failed",
            },
            None,
            "failed",
        ),
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "setup",
                "outcome": "failed",
            },
            None,
            "broken",
        ),
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "teardown",
                "outcome": "failed",
            },
            None,
            "broken",
        ),
        (
            {
                "passed": False,
                "failed": False,
                "skipped": True,
                "when": "call",
                "outcome": "skipped",
            },
            None,
            "skipped",
        ),
        (
            {
                "passed": False,
                "failed": False,
                "skipped": True,
                "when": "setup",
                "outcome": "skipped",
            },
            None,
            "skipped",
        ),
        (
            {
                "passed": False,
                "failed": False,
                "skipped": False,
                "when": "call",
                "outcome": "rerun",
            },
            None,
            "failed",
        ),
        (
            {
                "passed": False,
                "failed": False,
                "skipped": False,
                "when": "setup",
                "outcome": "rerun",
            },
            None,
            "broken",
        ),
        (
            {
                "passed": False,
                "failed": False,
                "skipped": False,
                "when": "teardown",
                "outcome": "rerun",
            },
            None,
            "broken",
        ),
        (
            {
                "passed": False,
                "failed": False,
                "skipped": True,
                "when": "call",
                "outcome": "skipped",
                "wasxfail": "bug",
            },
            None,
            "xfail",
        ),
        (
            {
                "passed": False,
                "failed": False,
                "skipped": True,
                "when": "setup",
                "outcome": "skipped",
            },
            "",
            "xfail",
        ),
        (
            {
                "passed": True,
                "failed": False,
                "skipped": False,
                "when": "call",
                "outcome": "passed",
                "wasxfail": "bug",
            },
            None,
            "xpass",
        ),
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "???",
                "outcome": "failed",
                "node": SimpleNamespace(gateway=SimpleNamespace(id="gw1")),
            },
            None,
            "broken",
        ),
    ],
)
def test_map_status(report_attrs: dict[str, Any], wasxfail_kw: str | None, expected: str) -> None:
    report = SimpleNamespace(**report_attrs)
    assert reports.map_status(report, wasxfail=wasxfail_kw) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("phase", "outcome", "identity"),
    [
        ("???", "failed", {}),
        ("???", "failed", {"node": None, "worker_id": ""}),
        ("???", "passed", {"worker_id": "gw0"}),
        ("???", "skipped", {"worker_id": "gw0"}),
        ("custom_phase", "failed", {"worker_id": "gw0"}),
    ],
)
def test_unknown_or_nonfailed_reports_are_not_worker_crashes(
    phase: str, outcome: str, identity: dict[str, Any]
) -> None:
    report = SimpleNamespace(
        when=phase,
        outcome=outcome,
        failed=outcome == "failed",
        passed=outcome == "passed",
        skipped=outcome == "skipped",
        **identity,
    )
    assert not is_worker_crash(report)
    assert reports.map_status(report) != "broken"  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("report_attrs", "call_info", "expected"),
    [
        # Strict XPASS string longrepr
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "call",
                "outcome": "failed",
                "longrepr": "[XPASS(strict)] ticket-7",
            },
            None,
            ("XPassStrict", "[XPASS(strict)] ticket-7"),
        ),
        # Non-strict XPASS
        (
            {
                "passed": True,
                "failed": False,
                "skipped": False,
                "when": "call",
                "outcome": "passed",
                "wasxfail": "ticket-7",
            },
            None,
            ("", "ticket-7"),
        ),
        # Serialized xdist dict longrepr
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "call",
                "outcome": "failed",
                "longrepr": {"reprcrash": {"message": "E   TimeoutError: gateway timed out"}},
            },
            None,
            ("Error", "E   TimeoutError: gateway timed out"),
        ),
        # Object ReprCrash fallback
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "call",
                "outcome": "failed",
                "longrepr": SimpleNamespace(reprcrash=SimpleNamespace(message="KeyError: 'id'")),
            },
            None,
            ("Error", "KeyError: 'id'"),
        ),
        # Worker crash
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "???",
                "outcome": "failed",
                "worker_id": "gw0",
                "longrepr": "node down: Not properly terminated",
            },
            None,
            ("WorkerCrash", "node down: Not properly terminated"),
        ),
        # Skipped / passed produce empty diagnostics
        (
            {
                "passed": False,
                "failed": False,
                "skipped": True,
                "when": "setup",
                "outcome": "skipped",
                "longrepr": ("test.py", 1, "Skipped: reason"),
            },
            None,
            ("", ""),
        ),
        # Empty excinfo value falls back to wasxfail
        (
            {
                "passed": False,
                "failed": False,
                "skipped": True,
                "when": "call",
                "outcome": "skipped",
                "wasxfail": "fallback reason",
                "longrepr": None,
            },
            SimpleNamespace(excinfo=SimpleNamespace(typename="AssertionError", value="")),
            ("AssertionError", "fallback reason"),
        ),
        # Bare xfail without longrepr
        (
            {
                "passed": False,
                "failed": False,
                "skipped": True,
                "when": "call",
                "outcome": "skipped",
                "wasxfail": "fallback reason",
                "longrepr": None,
            },
            None,
            ("XFailed", "fallback reason"),
        ),
        # Tuple longrepr on xfail
        (
            {
                "passed": False,
                "failed": False,
                "skipped": True,
                "when": "setup",
                "outcome": "skipped",
                "wasxfail": "tuple reason",
                "longrepr": ("test.py", 5, "XFailed: expected"),
            },
            None,
            ("XFailed", "XFailed: expected"),
        ),
        # Plain string longrepr
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "call",
                "outcome": "failed",
                "longrepr": "plain failure message",
            },
            None,
            ("Error", "plain failure message"),
        ),
        # Failed with None longrepr
        (
            {
                "passed": False,
                "failed": True,
                "skipped": False,
                "when": "call",
                "outcome": "failed",
                "longrepr": None,
            },
            None,
            ("", ""),
        ),
    ],
)
def test_extract_diagnostics_cases(
    report_attrs: dict[str, Any], call_info: Any, expected: tuple[str, str]
) -> None:
    assert reports.extract_diagnostics(SimpleNamespace(**report_attrs), call_info) == expected


def test_extract_diagnostics_sanitizes_surrogates_and_truncates() -> None:
    long_msg = "bad \ud800 " + ("x" * 3000)
    rep = SimpleNamespace(
        passed=False, failed=True, skipped=False, when="call", outcome="failed", longrepr=None
    )
    call_info = SimpleNamespace(excinfo=SimpleNamespace(typename="ValueError", value=long_msg))
    err_type, err_msg = reports.extract_diagnostics(rep, call_info)
    assert err_type == "ValueError"
    assert len(err_msg) == 2048
    assert err_msg.endswith("...")
    err_msg.encode("utf-8")


def test_clean_text_handles_unprintable_exception_value() -> None:
    class BadStr:
        def __str__(self) -> str:
            raise RuntimeError("broken __str__")

    rep = SimpleNamespace(
        passed=False, failed=True, skipped=False, when="call", outcome="failed", longrepr=None
    )
    call_info = SimpleNamespace(excinfo=SimpleNamespace(typename="CustomError", value=BadStr()))
    err_type, err_msg = reports.extract_diagnostics(rep, call_info)
    assert err_type == "CustomError"
    assert err_msg == "<unprintable BadStr>"


def test_reports_all_exports_is_worker_crash() -> None:
    assert "is_worker_crash" in reports.__all__


@pytest.mark.parametrize("empty_longrepr", ["", "   "])
def test_extract_diagnostics_empty_longrepr_on_xfail_falls_back_to_reason(
    empty_longrepr: str,
) -> None:
    rep = SimpleNamespace(
        passed=False,
        failed=False,
        skipped=True,
        when="call",
        outcome="skipped",
        wasxfail="known issue",
        longrepr=empty_longrepr,
    )
    assert reports.extract_diagnostics(rep) == ("XFailed", "known issue")


def test_extract_diagnostics_handles_broken_str_in_longrepr_and_reprcrash() -> None:
    class BadStr:
        def __str__(self) -> str:
            raise RuntimeError("broken __str__")

    rep_direct = SimpleNamespace(
        passed=False, failed=True, skipped=False, when="call", outcome="failed", longrepr=BadStr()
    )
    assert reports.extract_diagnostics(rep_direct) == ("Error", "<unprintable BadStr>")

    rep_dict = SimpleNamespace(
        passed=False,
        failed=True,
        skipped=False,
        when="call",
        outcome="failed",
        longrepr={"reprcrash": {"message": BadStr()}},
    )
    assert reports.extract_diagnostics(rep_dict) == ("Error", "<unprintable BadStr>")

    rep_obj = SimpleNamespace(
        passed=False,
        failed=True,
        skipped=False,
        when="call",
        outcome="failed",
        longrepr=SimpleNamespace(reprcrash=SimpleNamespace(message=BadStr())),
    )
    assert reports.extract_diagnostics(rep_obj) == ("Error", "<unprintable BadStr>")

    rep_tuple = SimpleNamespace(
        passed=False,
        failed=True,
        skipped=False,
        when="call",
        outcome="failed",
        longrepr=("test.py", 1, BadStr()),
    )
    assert reports.extract_diagnostics(rep_tuple) == ("Error", "<unprintable BadStr>")

    rep_crash = SimpleNamespace(
        passed=False,
        failed=True,
        skipped=False,
        when="???",
        outcome="failed",
        worker_id="gw0",
        longrepr=BadStr(),
    )
    assert reports.extract_diagnostics(rep_crash) == ("WorkerCrash", "<unprintable BadStr>")
