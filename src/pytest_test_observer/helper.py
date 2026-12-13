"""Small, plugin-agnostic helpers."""

from __future__ import annotations

import enum
import logging
from contextlib import suppress
from typing import Any

_logger = logging.getLogger("pytest_test_observer")


def as_str(value: Any) -> str:
    if isinstance(value, enum.Enum):
        return str(value.value)
    return str(value)


def as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    s = str(value).strip().lower()
    if s in ("true", "1", "yes", "on"):
        return True
    if s in ("false", "0", "no", "off", ""):
        return False
    return default


def parse_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("true", "1", "yes", "on"):
            return True
        if s in ("false", "0", "no", "off"):
            return False
    raise ValueError(f"{name} must be a boolean (true/false)")


def sanitize_utf8(value: str) -> str:
    return value.encode("utf-8", errors="replace").decode("utf-8")


def warn(message: str, *, stacklevel: int = 3) -> None:
    """Log diagnostics without changing the test suite's warning policy.

    A user-supplied logging handler can fail too; telemetry diagnostics must never
    interrupt checkpointing or change a test's outcome.
    """
    with suppress(Exception):
        _logger.warning(message, stacklevel=stacklevel)
