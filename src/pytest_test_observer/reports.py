"""Pytest and xdist report status mapping and diagnostics extraction."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pytest_test_observer.constants import TestStatus
from pytest_test_observer.helper import sanitize_utf8

if TYPE_CHECKING:
    import pytest

__all__ = (
    "extract_diagnostics",
    "is_worker_crash",
    "map_status",
)

_MAX_ERROR_TYPE_LEN = 256
_MAX_ERROR_MESSAGE_LEN = 2048


def is_worker_crash(report: Any) -> bool:
    """Recognize xdist's controller-generated failure report (phase ``???``)."""
    return bool(
        report.when == "???"
        and (report.failed or report.outcome == TestStatus.RERUN)
        and (getattr(report, "node", None) is not None or getattr(report, "worker_id", None))
    )


def map_status(report: pytest.TestReport, *, wasxfail: str | None = None) -> TestStatus:
    """Map a pytest TestReport to the observer status vocabulary."""
    if is_worker_crash(report):
        return TestStatus.BROKEN
    xfail_reason = getattr(report, "wasxfail", None) if wasxfail is None else wasxfail
    if report.skipped:
        return TestStatus.XFAIL if xfail_reason is not None else TestStatus.SKIPPED
    if report.passed:
        return TestStatus.XPASS if xfail_reason is not None else TestStatus.PASSED
    if report.failed or report.outcome == TestStatus.RERUN:
        if report.when == "call":
            return TestStatus.FAILED
        if report.when in ("setup", "teardown"):
            return TestStatus.BROKEN
    return TestStatus.UNKNOWN


def _clean_text(value: object, max_len: int | None = None) -> str:
    if value is None:
        return ""
    try:
        raw = str(value)
    except Exception:
        raw = f"<unprintable {type(value).__name__}>"
    text = sanitize_utf8(raw).strip()
    if max_len is not None and len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _longrepr_message(longrepr: Any) -> str:
    if isinstance(longrepr, dict):
        crash = longrepr.get("reprcrash")
        raw = crash.get("message") if isinstance(crash, dict) else None
    elif (crash := getattr(longrepr, "reprcrash", None)) is not None:
        raw = getattr(crash, "message", None)
    elif isinstance(longrepr, tuple) and len(longrepr) == 3:
        raw = longrepr[2]
    else:
        raw = None
    return _clean_text(raw, _MAX_ERROR_MESSAGE_LEN) or _clean_text(longrepr, _MAX_ERROR_MESSAGE_LEN)


def extract_diagnostics(
    report: Any,
    call: Any = None,
    *,
    wasxfail: str | None = None,
) -> tuple[str, str]:
    """Extract sanitized, bounded ``(error_type, error_message)`` for a report."""
    xfail_reason = getattr(report, "wasxfail", None) if wasxfail is None else wasxfail
    status = map_status(report, wasxfail=xfail_reason)
    if status in (TestStatus.PASSED, TestStatus.SKIPPED, TestStatus.UNKNOWN):
        return "", ""
    if status == TestStatus.XPASS:
        return "", _clean_text(xfail_reason, _MAX_ERROR_MESSAGE_LEN)

    longrepr = getattr(report, "longrepr", None)
    if is_worker_crash(report):
        return "WorkerCrash", _longrepr_message(longrepr)

    excinfo = getattr(call, "excinfo", None)
    if excinfo is not None:
        err_type = _clean_text(getattr(excinfo, "typename", None), _MAX_ERROR_TYPE_LEN) or "Error"
        msg = _clean_text(getattr(excinfo, "value", None), _MAX_ERROR_MESSAGE_LEN)
        if not msg and xfail_reason:
            msg = _clean_text(xfail_reason, _MAX_ERROR_MESSAGE_LEN)
        return err_type, msg

    if isinstance(longrepr, str) and longrepr.startswith("[XPASS(strict)]"):
        return "XPassStrict", _clean_text(longrepr, _MAX_ERROR_MESSAGE_LEN)

    if msg := _longrepr_message(longrepr):
        return ("XFailed" if status == TestStatus.XFAIL else "Error"), msg

    if status == TestStatus.XFAIL:
        return "XFailed", _clean_text(xfail_reason, _MAX_ERROR_MESSAGE_LEN)

    return "", ""
