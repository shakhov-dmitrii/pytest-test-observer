from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pytest_test_observer import buffer, replay

DEST = {"endpoint": "http://localhost:8123", "db": "default", "table": "pytest_results"}


def _row(nodeid: str = "test_a.py::test_ok") -> dict:
    return {
        "run_id": "run-1",
        "nodeid": nodeid,
        "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "status": "passed",
        "when_phase": "call",
        "duration": 0.1,
    }


class _FakeReporter:
    def __init__(
        self, *, url="http://localhost:8123", db="default", table="pytest_results", ok=True
    ):
        self.url = url
        self.db = db
        self.table = table
        self.ok = ok
        self.flushed_results: list[list[dict]] = []
        self.flushed_events: list[list[dict]] = []

    def flush(self, rows, run_id, *, buffer_on_failure=True):
        assert buffer_on_failure is False
        self.flushed_results.append(rows)
        return self.ok

    def flush_events(self, rows, run_id, *, buffer_on_failure=True):
        assert buffer_on_failure is False
        self.flushed_events.append(rows)
        return self.ok

    def close(self):
        pass


def test_replay_v1_batch_deletes_on_success_and_keeps_on_keep(tmp_path: Path) -> None:
    path = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=DEST, directory=tmp_path
    )
    rep = _FakeReporter()

    count, skipped, ok = replay.replay_file(rep, path, keep=True)
    assert (count, skipped, ok) == (1, 0, True)
    assert path.exists()

    count, skipped, ok = replay.replay_file(rep, path, keep=False)
    assert (count, skipped, ok) == (1, 0, True)
    assert not path.exists()


def test_replay_v1_events_batch(tmp_path: Path) -> None:
    ev = {
        "run_id": "run-1",
        "nodeid": "test_a.py::test_ok",
        "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "seq": 0,
        "event_name": "step",
        "payload": {"k": "v"},
    }
    path = buffer.write_batch([ev], "run-1", kind="events", destination=DEST, directory=tmp_path)
    rep = _FakeReporter()

    count, skipped, ok = replay.replay_file(rep, path)
    assert (count, skipped, ok) == (1, 0, True)
    assert len(rep.flushed_events) == 1
    assert not path.exists()


def test_replay_rejects_destination_mismatch_unless_overridden(tmp_path: Path) -> None:
    path = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=DEST, directory=tmp_path
    )
    rep = _FakeReporter(table="other_table")

    assert replay.replay_file(rep, path) == (0, 0, False)
    assert path.exists()

    assert replay.replay_file(rep, path, override_destination=True) == (1, 0, True)
    assert not path.exists()


def test_replay_legacy_requires_flag(tmp_path: Path) -> None:
    legacy = tmp_path / "run-1.jsonl"
    legacy.write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "nodeid": "test_a.py::test_old",
                "timestamp": "2026-01-01T00:00:00+00:00",
                "status": "passed",
                "when_phase": "call",
                "duration": 0.2,
            }
        )
        + "\nnot-json\n",
        encoding="utf-8",
    )
    rep = _FakeReporter()
    assert replay.replay_file(rep, legacy, allow_legacy=False) == (0, 0, False)
    assert legacy.exists()

    count, skipped, ok = replay.replay_file(rep, legacy, allow_legacy=True)
    assert (count, skipped, ok) == (1, 1, True)
    assert not legacy.exists()
    assert rep.flushed_results[0][0]["record_id"]


def test_replay_retains_file_on_flush_failure(tmp_path: Path) -> None:
    path = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=DEST, directory=tmp_path
    )
    rep = _FakeReporter(ok=False)
    assert replay.replay_file(rep, path) == (0, 0, False)
    assert path.exists()


def test_main_dry_run_and_cli_validation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert replay.main([str(tmp_path)]) == 0
    assert "no buffer files found" in capsys.readouterr().err

    path = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=DEST, directory=tmp_path
    )
    assert replay.main(["--dry-run", str(tmp_path)]) == 0
    assert str(path) in capsys.readouterr().out

    assert replay.main([str(tmp_path)]) == 2
    assert "--ch-url is required" in capsys.readouterr().err


def test_main_replays_directory_with_mock_reporter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=DEST, directory=tmp_path
    )
    fake = _FakeReporter()
    factory = MagicMock(return_value=fake)
    monkeypatch.setattr(replay, "ClickHouseReporter", factory)

    rc = replay.main(["--ch-url=localhost:8123", str(tmp_path)])
    assert rc == 0
    assert not path.exists()
    factory.assert_called_once()


def test_replay_legacy_all_malformed_retains_file_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warn = MagicMock()
    monkeypatch.setattr(replay, "warn", warn)
    rep = _FakeReporter()

    malformed = tmp_path / "run-bad.jsonl"
    malformed.write_text("not json\n{broken\n[1, 2, 3]\n", encoding="utf-8")

    assert replay.replay_file(rep, malformed, allow_legacy=True) == (0, 3, False)
    assert malformed.exists()
    assert rep.flushed_results == []
    assert rep.flushed_events == []
    warn.assert_called_once()
    assert "no valid rows" in warn.call_args.args[0]

    warn.reset_mock()
    empty = tmp_path / "run-empty.jsonl"
    empty.write_text("", encoding="utf-8")

    assert replay.replay_file(rep, empty, allow_legacy=True) == (0, 0, True)
    assert empty.exists()
    assert rep.flushed_results == []
    assert rep.flushed_events == []
    warn.assert_not_called()


def test_find_buffer_files_warns_only_for_explicit_missing_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warn = MagicMock()
    monkeypatch.setattr(replay, "warn", warn)

    missing = tmp_path / "does-not-exist"
    assert replay.find_buffer_files([missing]) == []
    warn.assert_called_once()
    assert "no such file or directory" in warn.call_args.args[0]

    warn.reset_mock()
    monkeypatch.setenv("PYTEST_OBSERVER_BUFFER_DIR", str(tmp_path / "missing-buffer"))
    assert replay.find_buffer_files([]) == []
    warn.assert_not_called()


def test_main_allow_legacy_requires_db_and_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    legacy = tmp_path / "run-legacy.jsonl"
    legacy.write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "nodeid": "test_a.py::test_old",
                "timestamp": "2026-01-01T00:00:00+00:00",
                "status": "passed",
                "when_phase": "call",
                "duration": 0.2,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    base = ["--allow-legacy", "--ch-url=localhost:8123", str(tmp_path)]

    assert replay.main([*base, "--ch-table=pytest_results"]) == 2
    err = capsys.readouterr().err
    assert "error:" in err
    assert "--allow-legacy requires --ch-db and --ch-table" in err

    assert replay.main([*base, "--ch-db=default"]) == 2
    err = capsys.readouterr().err
    assert "error:" in err
    assert "--allow-legacy requires --ch-db and --ch-table" in err
    assert legacy.exists()

    rep = _FakeReporter()
    factory = MagicMock(return_value=rep)
    monkeypatch.setattr(replay, "ClickHouseReporter", factory)

    assert replay.main([*base, "--ch-db=default", "--ch-table=pytest_results"]) == 0
    factory.assert_called_once()
    assert not legacy.exists()
    assert rep.flushed_results[0][0]["record_id"]


def test_main_reads_v1_batch_once_and_handles_corrupt_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    valid = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=DEST, directory=tmp_path
    )
    corrupt = tmp_path / "corrupt.jsonl"
    corrupt.write_text(
        json.dumps(
            {
                "_observer_batch": {
                    "format_version": buffer.FORMAT_VERSION,
                    "run_id": "run-1",
                    "kind": "results",
                    "destination": {
                        "endpoint": DEST["endpoint"],
                        "db": "not a valid db",
                        "table": DEST["table"],
                    },
                    "row_count": 1,
                }
            }
        )
        + "\n"
        + json.dumps(_row(), default=str)
        + "\n",
        encoding="utf-8",
    )

    calls: list[Path] = []
    original_read_batch = buffer.read_batch

    def spy_read_batch(path: Path) -> tuple[dict, list[dict]]:
        calls.append(path)
        return original_read_batch(path)

    monkeypatch.setattr(buffer, "read_batch", spy_read_batch)

    rep = _FakeReporter()
    factory = MagicMock(return_value=rep)
    monkeypatch.setattr(replay, "ClickHouseReporter", factory)

    rc = replay.main(
        [
            "--ch-url=localhost:8123",
            "--ch-db=default",
            "--ch-table=pytest_results",
            str(tmp_path),
        ]
    )

    assert rc == 1
    assert calls.count(valid) == 1
    assert calls.count(corrupt) == 1
    assert len(calls) == 2
    assert not valid.exists()
    assert corrupt.exists()


def test_replay_unlink_failure_reports_replayed_rows_not_invalid_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=DEST, directory=tmp_path
    )
    warn = MagicMock()
    monkeypatch.setattr(replay, "warn", warn)

    def fail_unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", fail_unlink)
    rep = _FakeReporter()

    assert replay.replay_file(rep, path) == (1, 0, False)
    assert len(rep.flushed_results) == 1
    assert path.exists()
    warn.assert_called_once()
    assert "failed to delete file" in warn.call_args.args[0]
    assert "invalid batch" not in warn.call_args.args[0]


def test_main_uses_batch_destination_without_cli_db_and_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_dest = {"endpoint": "http://localhost:8123", "db": "analytics", "table": "ci_results"}
    path = buffer.write_batch(
        [_row()], "run-1", kind="results", destination=custom_dest, directory=tmp_path
    )
    fake = _FakeReporter(db="analytics", table="ci_results")
    factory = MagicMock(return_value=fake)
    monkeypatch.setattr(replay, "ClickHouseReporter", factory)

    rc = replay.main(["--ch-url=localhost:8123", str(tmp_path)])

    assert rc == 0
    assert not path.exists()
    factory.assert_called_once()
    assert factory.call_args.kwargs["db"] == "analytics"
    assert factory.call_args.kwargs["table"] == "ci_results"
