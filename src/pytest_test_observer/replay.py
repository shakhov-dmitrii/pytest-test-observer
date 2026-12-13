"""Replay buffered JSONL batches into ClickHouse."""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from pytest_test_observer import buffer
from pytest_test_observer.constants import EVENTS_SUFFIX
from pytest_test_observer.events import EVENTS_COLUMN_DEFAULTS
from pytest_test_observer.helper import parse_bool, warn
from pytest_test_observer.reporter import ClickHouseReporter
from pytest_test_observer.schema import (
    COLUMN_DEFAULTS,
    SchemaError,
    validate_table_base,
    validate_table_name,
)


class _ReplayReporter(Protocol):
    url: str
    db: str
    table: str

    def flush(
        self, rows: list[dict[str, Any]], run_id: str, *, buffer_on_failure: bool = True
    ) -> bool: ...

    def flush_events(
        self, rows: list[dict[str, Any]], run_id: str, *, buffer_on_failure: bool = True
    ) -> bool: ...


def parse_jsonl_text(text: str, defaults: dict) -> tuple[list[dict], int]:
    """Parse legacy headerless JSONL, backfilling missing columns from defaults."""
    rows: list[dict] = []
    skipped = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if not isinstance(row, dict):
            skipped += 1
            continue
        for column, default in defaults.items():
            if column not in row:
                row[column] = type(default)() if isinstance(default, (list, dict)) else default
        if not row.get("record_id"):
            row["record_id"] = str(uuid.uuid4())
        rows.append(row)
    return rows, skipped


def replay_file(
    reporter: _ReplayReporter | Callable[[str, str], _ReplayReporter],
    path: Path,
    *,
    keep: bool = False,
    override_destination: bool = False,
    allow_legacy: bool = False,
) -> tuple[int, int, bool]:
    """Replay a single batch file. Returns ``(rows_sent, skipped_lines, ok)``."""
    try:
        try:
            metadata, rows = buffer.read_batch(path)
        except buffer.LegacyBatch:
            if not allow_legacy:
                warn(f"[replay] legacy headerless file requires --allow-legacy: {path}")
                return 0, 0, False
            kind = "events" if path.stem.endswith(EVENTS_SUFFIX) else "results"
            defaults = EVENTS_COLUMN_DEFAULTS if kind == "events" else COLUMN_DEFAULTS
            rows, skipped = parse_jsonl_text(path.read_text(encoding="utf-8"), defaults)
            run_id = path.stem[: -len(EVENTS_SUFFIX)] if kind == "events" else path.stem
            if not rows:
                if skipped > 0:
                    warn(f"[replay] {path}: no valid rows ({skipped} skipped)")
                    return 0, skipped, False
                return 0, 0, True
            target = reporter("default", "pytest_results") if callable(reporter) else reporter
        else:
            dest = metadata["destination"]
            target = reporter(dest["db"], dest["table"]) if callable(reporter) else reporter
            actual = {
                "endpoint": buffer.canonical_endpoint(target.url),
                "db": target.db,
                "table": target.table,
            }
            if actual != dest and not override_destination:
                warn(
                    f"[replay] destination mismatch for {path}; "
                    "use --override-destination to redirect"
                )
                return 0, 0, False
            kind = metadata["kind"]
            run_id = metadata["run_id"]
            skipped = 0
        flush = target.flush_events if kind == "events" else target.flush
        ok = flush(rows, run_id, buffer_on_failure=False)
        if ok and not keep:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                warn(
                    f"[replay] {path}: replayed {len(rows)} rows, but failed to delete file ({exc})"
                )
                return len(rows), skipped, False
        return len(rows) if ok else 0, skipped, ok
    except (buffer.InvalidBatch, OSError, UnicodeDecodeError) as exc:
        warn(f"[replay] {path}: invalid batch ({exc})")
        return 0, 0, False
    except Exception as exc:
        warn(f"[replay] {path}: operation failed ({type(exc).__name__})")
        return 0, 0, False


def find_buffer_files(paths: list[Path]) -> list[Path]:
    """Find ``.jsonl`` files under given paths or the default buffer directory."""
    roots = paths or [buffer.buffer_dir()]
    found: set[Path] = set()
    for root in roots:
        if not root.exists():
            if paths:
                warn(f"[replay] no such file or directory: {root}")
            continue
        if root.is_dir():
            found.update(root.rglob("*.jsonl"))
        elif root.is_file():
            found.add(root)
    return sorted(found)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="files or directories to replay (defaults to the buffer directory)",
    )
    parser.add_argument(
        "--ch-url",
        default=os.environ.get("PYTEST_OBSERVER_CH_URL"),
        help="ClickHouse URL (or set PYTEST_OBSERVER_CH_URL)",
    )
    parser.add_argument("--ch-user", default=os.environ.get("PYTEST_OBSERVER_CH_USER") or "default")
    parser.add_argument("--ch-password", default=os.environ.get("PYTEST_OBSERVER_CH_PASSWORD", ""))
    parser.add_argument("--ch-db", default=os.environ.get("PYTEST_OBSERVER_CH_DB"))
    parser.add_argument("--ch-table", default=os.environ.get("PYTEST_OBSERVER_CH_TABLE"))
    parser.add_argument(
        "--ch-auto-migrate",
        default=os.environ.get("PYTEST_OBSERVER_CH_AUTO_MIGRATE") or "true",
        help="automatically create/migrate tables (default: true)",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep files after a successful replay",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list files that would be replayed without sending anything",
    )
    parser.add_argument(
        "--override-destination",
        action="store_true",
        help="replay batches even if their destination differs from the reporter",
    )
    parser.add_argument(
        "--allow-legacy",
        action="store_true",
        help="allow replaying headerless legacy JSONL files (requires --ch-db and --ch-table)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    files = find_buffer_files(args.paths)
    if not files:
        print("no buffer files found", file=sys.stderr)
        return 0
    if args.dry_run:
        for path in files:
            print(f"would replay {path}")
        return 0
    try:
        if not args.ch_url:
            raise ValueError("--ch-url is required (or set PYTEST_OBSERVER_CH_URL)")
        if args.allow_legacy and (not args.ch_db or not args.ch_table):
            raise ValueError("--allow-legacy requires --ch-db and --ch-table")
        endpoint = buffer.canonical_endpoint(args.ch_url)
        auto_migrate = parse_bool(args.ch_auto_migrate, "ch_auto_migrate")
        if args.ch_db:
            validate_table_name(args.ch_db, label="ch_db")
        if args.ch_table:
            validate_table_base(args.ch_table)
    except (SchemaError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    reporters: dict[tuple[str, str], ClickHouseReporter] = {}

    def select_reporter(batch_db: str, batch_table: str) -> ClickHouseReporter:
        key = (args.ch_db or batch_db, args.ch_table or batch_table)
        if key not in reporters:
            reporters[key] = ClickHouseReporter(
                url=endpoint,
                user=args.ch_user,
                password=args.ch_password,
                db=key[0],
                table=key[1],
                auto_migrate=auto_migrate,
            )
        return reporters[key]

    rows_total = 0
    skipped_total = 0
    failures = 0
    try:
        for path in files:
            count, skipped, ok = replay_file(
                select_reporter,
                path,
                keep=args.keep,
                override_destination=args.override_destination,
                allow_legacy=args.allow_legacy,
            )
            rows_total += count
            skipped_total += skipped
            failures += not ok
            print(f"  {path}: {count} rows, {skipped} skipped — {'ok' if ok else 'FAILED'}")
    finally:
        for reporter in reporters.values():
            reporter.close()

    print(
        f"done: {rows_total} rows replayed across {len(files)} files; "
        f"{skipped_total} malformed lines skipped; {failures} files failed."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
