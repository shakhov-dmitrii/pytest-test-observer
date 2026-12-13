from __future__ import annotations

import enum
import logging
import warnings
from importlib.metadata import version

import pytest

import pytest_test_observer
from pytest_test_observer.helper import as_bool, as_str, parse_bool, warn


class _Severity(str, enum.Enum):
    CRITICAL = "critical"


class _Plain(enum.Enum):
    A = 1


@pytest.mark.parametrize(
    ("value", "default", "expected"),
    [
        ("true", False, True),
        ("True", False, True),
        ("1", False, True),
        ("yes", False, True),
        ("on", False, True),
        ("false", True, False),
        ("False", True, False),
        ("0", True, False),
        ("no", True, False),
        ("off", True, False),
        ("", True, False),
        (True, False, True),
        (False, True, False),
        (None, False, False),
        (None, True, True),
        ("maybe", False, False),
        ("maybe", True, True),
    ],
)
def test_as_bool(value: object, default: bool, expected: bool) -> None:
    assert as_bool(value, default=default) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        ("true", True),
        (" TRUE ", True),
        ("1", True),
        ("Yes", True),
        ("on", True),
        ("false", False),
        (" FALSE ", False),
        ("0", False),
        ("No", False),
        ("off", False),
    ],
)
def test_parse_bool_accepts_valid_values(value: object, expected: bool) -> None:
    assert parse_bool(value, "custom_events") is expected


@pytest.mark.parametrize("value", ["tru", "maybe", "", None, 1, 0])
def test_parse_bool_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match=r"^custom_events must be a boolean \(true/false\)$"):
        parse_bool(value, "custom_events")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_Severity.CRITICAL, "critical"),
        (_Plain.A, "1"),
        ("hello", "hello"),
        (42, "42"),
        (None, "None"),
    ],
)
def test_as_str(value: object, expected: str) -> None:
    assert as_str(value) == expected


def test_version_matches_package_metadata() -> None:
    assert pytest_test_observer.__version__ == version("pytest-test-observer")


def test_warn_logs_diagnostic_without_touching_warning_filters(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        filters_before = list(warnings.filters)
        warn("telemetry unavailable", stacklevel=1)
        assert warnings.filters == filters_before
        with pytest.raises(UserWarning, match="user warning"):
            warnings.warn("user warning", stacklevel=1)
    assert caplog.record_tuples == [
        ("pytest_test_observer", logging.WARNING, "telemetry unavailable")
    ]


def test_warn_survives_broken_logging_handler() -> None:
    class BrokenHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            raise RuntimeError("custom sink unavailable")

    logger = logging.getLogger("pytest_test_observer")
    handler = BrokenHandler()
    logger.addHandler(handler)
    try:
        warn("telemetry unavailable")
    finally:
        logger.removeHandler(handler)
