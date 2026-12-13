"""Driver for the load test.

Runs the parametrized suite twice: once with the plugin inert (baseline),
once with --ch-url pointing at a local ClickHouse. Reports wall-clock and
peak RSS for each, then queries the resulting table to verify the row count
and status distribution match expectations.

    uv run python loadtest/run_loadtest.py
    LOADTEST_COUNT=5000 uv run python loadtest/run_loadtest.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid

from pytest_test_observer.reporter import ClickHouseReporter
from pytest_test_observer.schema import validate_table_base


def _connection():
    return {
        "url": os.environ.get(
            "LOADTEST_CH_URL", os.environ.get("PYTEST_OBSERVER_CH_URL", "localhost:8123")
        ),
        "user": os.environ.get("PYTEST_OBSERVER_CH_USER", "default"),
        "password": os.environ.get("PYTEST_OBSERVER_CH_PASSWORD", ""),
        "db": os.environ.get("PYTEST_OBSERVER_CH_DB", "default"),
    }


def _human_bytes(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024:
            return f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} TiB"


def _run(label: str, args: list, env: dict | None = None, metrics_path: str | None = None) -> int:
    print(f"\n=== {label} ===", flush=True)
    print(f"$ {sys.executable} -m pytest {' '.join(args)}", flush=True)
    full_env = {**os.environ, **(env or {})}
    if metrics_path:
        full_env["PYTEST_OBSERVER_METRICS_FILE"] = metrics_path
        # ensure stale data isn't reused
        if os.path.exists(metrics_path):
            os.remove(metrics_path)
    start = time.perf_counter()
    with subprocess.Popen([sys.executable, "-m", "pytest", *args], env=full_env) as proc:
        if hasattr(os, "wait4"):
            _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            scale = 1024 * 1024 if sys.platform == "darwin" else 1024
            rss = f"{usage.ru_maxrss / scale:.1f} MiB"
        else:
            proc.wait()
            rss = "unavailable"
    elapsed = time.perf_counter() - start
    print(f"  exit={proc.returncode} elapsed={elapsed:.2f}s peak_child_rss={rss}")
    if metrics_path and os.path.exists(metrics_path):
        with open(metrics_path) as f:
            m = json.load(f)
        rows = m.get("rows", 0)
        flush_s = m.get("flush_seconds", 0.0)
        bytes_w = m.get("bytes_written", 0)
        rps = (rows / flush_s) if flush_s > 0 else 0
        bps = (bytes_w / flush_s) if flush_s > 0 else 0
        print(
            f"  flush: acknowledged_rows={rows}  data={_human_bytes(bytes_w)}  "
            f"duration={flush_s:.3f}s  ({rps:,.0f} rows/s, {_human_bytes(bps)}/s)"
        )
    return proc.returncode


def _ch_query(sql: str) -> str:
    reporter = ClickHouseReporter(**_connection(), table="loadtest_probe")
    try:
        rows = reporter._get_client().query(sql).result_rows
        return "\n".join("\t".join(str(value) for value in row) for row in rows)
    finally:
        reporter.close()


def _verify_clickhouse(table: str, expect_xdist: bool = False) -> None:
    table = validate_table_base(table)
    db = _connection()["db"]
    from pytest_test_observer.schema import validate_table_name

    db = validate_table_name(db)
    report_view = f"{db}.{table}_current"
    tests_subquery = (
        "(SELECT run_id, nodeid, execution_id, "
        "multiIf("
        "countIf(status = 'broken') > 0, 'broken', "
        "countIf(status = 'failed') > 0, 'failed', "
        "countIf(status = 'xpass' AND when_phase = 'call' AND report_kind != 'subtest') > 0, 'xpass', "
        "countIf(status = 'xfail' AND report_kind != 'subtest') > 0, 'xfail', "
        "countIf(status = 'passed' AND when_phase = 'call' AND report_kind != 'subtest') > 0, 'passed', "
        "countIf(status = 'skipped' AND report_kind != 'subtest') > 0, 'skipped', "
        "'unknown') AS status, "
        "anyIf(worker_id, worker_id != '') AS worker_id "
        f"FROM {report_view} GROUP BY run_id, nodeid, execution_id)"
    )
    print(f"\n--- ClickHouse: {report_view} ---", flush=True)

    if __package__:
        from .test_load import expected_counts
    else:
        try:
            from test_load import expected_counts
        except ImportError:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            from test_load import expected_counts

    expected = expected_counts()
    expected_total = sum(expected.values())

    actual_total = int(_ch_query(f"SELECT count() FROM {tests_subquery}"))
    print(f"  rows in ClickHouse: {actual_total} (expected {expected_total})")

    distribution = _ch_query(
        f"SELECT status, count() AS n FROM {tests_subquery} GROUP BY status ORDER BY n DESC"
    )
    actual = {}
    print("  status distribution:")
    for line in distribution.splitlines():
        status, n = line.split("\t")
        actual[status] = int(n)
        marker = "OK" if actual[status] == expected.get(status, 0) else "MISMATCH"
        print(f"    {status:<10} {n:>8}  (expected {expected.get(status, 0)})  [{marker}]")

    expected_phases = {
        "setup": expected_total,
        "call": expected_total - expected.get("broken", 0),
        "teardown": expected_total,
    }
    actual_phases = {}
    print("  phase report distribution:")
    for line in _ch_query(
        f"SELECT when_phase, count() FROM {report_view} GROUP BY when_phase ORDER BY when_phase"
    ).splitlines():
        phase, n = line.split("\t")
        actual_phases[phase] = int(n)
        marker = "OK" if actual_phases[phase] == expected_phases.get(phase, 0) else "MISMATCH"
        print(f"    {phase:<10} {n:>8}  (expected {expected_phases.get(phase, 0)})  [{marker}]")
    report_count, unique_phases = map(
        int,
        _ch_query(
            f"SELECT count(), uniqExact(tuple(nodeid, execution_id, attempt, when_phase)) "
            f"FROM {report_view}"
        ).split("\t"),
    )
    expected_reports = sum(expected_phases.values())
    print(
        f"  phase reports: {report_count} (expected {expected_reports}); "
        f"unique test/attempt/phase: {unique_phases}"
    )

    worker_ids = _ch_query(
        f"SELECT worker_id, count() FROM {tests_subquery} GROUP BY worker_id ORDER BY worker_id"
    )
    print("  worker_id distribution:")
    worker_id_set = set()
    for line in worker_ids.splitlines():
        wid, n = line.split("\t")
        worker_id_set.add(wid)
        print(f"    {wid:<10} {n:>8}")

    counts_ok = (
        actual == {k: v for k, v in expected.items() if v} and actual_total == expected_total
    )
    reports_ok = (
        actual_phases == {phase: n for phase, n in expected_phases.items() if n}
        and report_count == expected_reports
        and unique_phases == report_count
    )
    workers_ok = (
        bool(worker_id_set) and all(w.startswith("gw") for w in worker_id_set)
        if expect_xdist
        else worker_id_set == {"master"}
    )
    if not counts_ok or not reports_ok or not workers_ok:
        raise AssertionError(
            f"counts_ok={counts_ok}, reports_ok={reports_ok}, workers_ok={workers_ok}; "
            f"observed={actual}"
        )
    print("  PASS: final test counts, phase reports, statuses and worker identities match.")


def main() -> None:
    count = os.environ.get("LOADTEST_COUNT", "20000")
    workers = int(os.environ.get("LOADTEST_XDIST_WORKERS", "4"))
    table_single = f"loadtest_{uuid.uuid4().hex[:8]}"
    table_xdist = f"loadtest_xdist_{uuid.uuid4().hex[:8]}"
    common = [
        "loadtest/test_load.py",
        "-q",
        "--no-header",
        "--tb=no",
        "-p",
        "no:cacheprovider",
        "--observer-flush-timeout=120",
    ]
    print(f"LOADTEST_COUNT={count}, xdist_workers={workers}", flush=True)

    with tempfile.TemporaryDirectory(prefix="pytest-observer-loadtest-") as tmp:
        m_single = os.path.join(tmp, "single.json")
        m_xdist = os.path.join(tmp, "xdist.json")

        print("\n[1/3] baseline (plugin inert, no --ch-url) — measures pytest overhead alone")
        baseline_exit = _run("baseline", [*common, "--ch-url="])
        if baseline_exit not in (0, 1):
            raise RuntimeError(f"baseline failed with unexpected exit {baseline_exit}")

        print("\n[2/3] with ClickHouse, single-process")
        actual_exit = _run(
            "with-clickhouse",
            [*common, f"--ch-url={_connection()['url']}", f"--ch-table={table_single}"],
            metrics_path=m_single,
        )
        if actual_exit != baseline_exit:
            raise AssertionError("observer changed pytest exit code")
        _verify_clickhouse(table_single, expect_xdist=False)

        print(f"\n[3/3] with ClickHouse + xdist (-n {workers}) — worker→master serialization")
        actual_exit = _run(
            "with-clickhouse-xdist",
            [
                *common,
                "-n",
                str(workers),
                f"--ch-url={_connection()['url']}",
                f"--ch-table={table_xdist}",
            ],
            metrics_path=m_xdist,
        )
        if actual_exit != baseline_exit:
            raise AssertionError("observer/xdist changed pytest exit code")
        _verify_clickhouse(table_xdist, expect_xdist=True)


if __name__ == "__main__":
    main()
