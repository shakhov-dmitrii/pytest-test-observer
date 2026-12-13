"""Crash-safe JSONL batch spool shared by the plugin and replay command."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pytest_test_observer.schema import SchemaError, validate_table_base, validate_table_name

FORMAT_VERSION = 1
_KINDS = ("results", "events")


class InvalidBatch(ValueError):
    """A batch file is incomplete, corrupt, or uses an unsupported format."""


class LegacyBatch(InvalidBatch):
    """A JSONL file without a versioned ``_observer_batch`` header."""


def buffer_dir() -> Path:
    if override := os.environ.get("PYTEST_OBSERVER_BUFFER_DIR"):
        return Path(override)
    root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return root / "pytest-test-observer"


def canonical_endpoint(url: str) -> str:
    """Normalize an HTTP(S) endpoint, rejecting embedded credentials or paths."""
    try:
        parsed = urlsplit(url if "://" in url else f"http://{url}")
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        port = (
            parsed.port if parsed.port is not None else (8443 if parsed.scheme == "https" else 8123)
        )
        if not port or any(c.isspace() for c in parsed.hostname):
            raise ValueError
        host = parsed.hostname.lower()
        host = f"[{host}]" if ":" in host else host
        return f"{parsed.scheme}://{host}:{port}"
    except ValueError:
        raise ValueError(
            "expected an HTTP(S) host and port without credentials or URL parameters"
        ) from None


def _destination(destination: dict) -> dict[str, str]:
    try:
        return {
            "endpoint": canonical_endpoint(destination["endpoint"]),
            "db": validate_table_name(destination["db"], label="ch_db"),
            "table": validate_table_base(destination["table"]),
        }
    except (ValueError, KeyError, TypeError, AttributeError, SchemaError):
        raise InvalidBatch("invalid destination") from None


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat(timespec="milliseconds")
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _json_line(value: Any) -> bytes:
    return (
        json.dumps(value, default=_json_default, allow_nan=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def write_batch(
    rows: list[dict],
    run_id: str,
    *,
    kind: str,
    destination: dict,
    directory: Path | None = None,
) -> Path:
    """Atomically write a versioned JSONL batch file."""
    if kind not in _KINDS:
        raise ValueError("unknown batch kind")
    root = Path(directory) if directory is not None else buffer_dir()
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{uuid.uuid4()}.jsonl"
    dest = _destination(destination)
    for row in rows:
        if not row.get("record_id"):
            row["record_id"] = str(uuid.uuid4())
    metadata = {
        "format_version": FORMAT_VERSION,
        "run_id": run_id,
        "kind": kind,
        "destination": dest,
        "row_count": len(rows),
    }
    content = _json_line({"_observer_batch": metadata}) + b"".join(_json_line(row) for row in rows)
    fd, temporary = tempfile.mkstemp(prefix=".batch-", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return path


def read_batch(path: Path) -> tuple[dict, list[dict]]:
    """Read and validate a versioned JSONL batch file."""
    raw = path.read_bytes()
    header, sep, body = raw.partition(b"\n")
    try:
        envelope = json.loads(header)
    except (ValueError, UnicodeDecodeError):
        raise LegacyBatch("missing batch header") from None
    if not isinstance(envelope, dict) or "_observer_batch" not in envelope:
        raise LegacyBatch("missing batch header")
    if not sep:
        raise InvalidBatch("invalid or truncated batch")
    try:
        metadata = envelope["_observer_batch"]
        if (
            type(metadata["format_version"]) is not int
            or metadata["format_version"] != FORMAT_VERSION
        ):
            raise InvalidBatch("unsupported batch format version")
        if metadata["kind"] not in _KINDS:
            raise InvalidBatch("unknown batch kind")
        if not isinstance(metadata["run_id"], str):
            raise InvalidBatch("invalid run ID")
        metadata["destination"] = _destination(metadata["destination"])
        rows = [json.loads(line) for line in body.splitlines() if line.strip()]
        if len(rows) != metadata["row_count"]:
            raise InvalidBatch("batch row count mismatch")
        if any(not isinstance(row, dict) for row in rows):
            raise InvalidBatch("batch row is not an object")
        return metadata, rows
    except InvalidBatch:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        raise InvalidBatch("invalid or truncated batch") from None
