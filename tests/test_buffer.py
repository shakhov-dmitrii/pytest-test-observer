from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pytest_test_observer import buffer

DEST = {"endpoint": "http://localhost:8123", "db": "default", "table": "pytest_results"}


def _row(**overrides):
    row = {
        "record_id": str(uuid.uuid4()),
        "run_id": "run-1",
        "nodeid": "test_a.py::test_ok",
        "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "status": "passed",
        "when_phase": "call",
        "duration": 0.1,
    }
    row.update(overrides)
    return row


def test_buffer_dir_default_and_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_OBSERVER_BUFFER_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert buffer.buffer_dir() == tmp_path / "pytest-test-observer"

    override = tmp_path / "custom"
    monkeypatch.setenv("PYTEST_OBSERVER_BUFFER_DIR", str(override))
    assert buffer.buffer_dir() == override


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("localhost", "http://localhost:8123"),
        ("localhost:9000", "http://localhost:9000"),
        ("https://CH.Example.com", "https://ch.example.com:8443"),
        ("http://[::1]:8123/", "http://[::1]:8123"),
    ],
)
def test_canonical_endpoint_valid(raw: str, expected: str) -> None:
    assert buffer.canonical_endpoint(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "ftp://localhost:8123",
        "http://user:pass@localhost:8123",
        "http://localhost:8123/path",
        "http://localhost:8123?foo=bar",
        "http://localhost:99999",
        "",
    ],
)
def test_canonical_endpoint_rejects_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        buffer.canonical_endpoint(raw)


def test_write_and_read_batch_roundtrip(tmp_path: Path) -> None:
    rows = [_row(nodeid="test_a.py::test_1"), _row(nodeid="test_a.py::test_2")]
    path = buffer.write_batch(rows, "run-1", kind="results", destination=DEST, directory=tmp_path)

    assert path.exists()
    assert path.suffix == ".jsonl"
    meta, loaded = buffer.read_batch(path)
    assert meta["format_version"] == buffer.FORMAT_VERSION
    assert meta["run_id"] == "run-1"
    assert meta["kind"] == "results"
    assert meta["destination"] == DEST
    assert meta["row_count"] == 2
    assert [r["nodeid"] for r in loaded] == ["test_a.py::test_1", "test_a.py::test_2"]
    assert loaded[0]["timestamp"] == "2026-01-01T00:00:00.000+00:00"


def test_write_batch_assigns_record_id_and_rejects_bad_kind(tmp_path: Path) -> None:
    row = _row()
    row.pop("record_id")
    path = buffer.write_batch([row], "run-1", kind="events", destination=DEST, directory=tmp_path)
    _, loaded = buffer.read_batch(path)
    assert uuid.UUID(loaded[0]["record_id"])

    with pytest.raises(ValueError, match="unknown batch kind"):
        buffer.write_batch([row], "run-1", kind="other", destination=DEST, directory=tmp_path)


def test_read_batch_rejects_corrupt_or_mismatched_files(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n", encoding="utf-8")
    with pytest.raises(buffer.InvalidBatch):
        buffer.read_batch(bad)

    path = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=DEST, directory=tmp_path
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    header["_observer_batch"]["row_count"] = 99
    path.write_text(json.dumps(header) + "\n" + lines[1] + "\n", encoding="utf-8")
    with pytest.raises(buffer.InvalidBatch, match="row count mismatch"):
        buffer.read_batch(path)

    header["_observer_batch"]["row_count"] = 1
    header["_observer_batch"]["format_version"] = 999
    path.write_text(json.dumps(header) + "\n" + lines[1] + "\n", encoding="utf-8")
    with pytest.raises(buffer.InvalidBatch, match="unsupported batch format version"):
        buffer.read_batch(path)
