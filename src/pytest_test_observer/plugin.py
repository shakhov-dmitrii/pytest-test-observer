from __future__ import annotations

import math
import os
import shlex
import time
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from pytest_test_observer import buffer
from pytest_test_observer.allure_compat import (
    empty_allure_meta,
    extract_allure_meta,
)
from pytest_test_observer.context import detect_ci_context, is_ci
from pytest_test_observer.delivery import Delivery
from pytest_test_observer.events import validate_event_input
from pytest_test_observer.helper import as_bool, parse_bool, sanitize_utf8, warn
from pytest_test_observer.models import AllureMeta
from pytest_test_observer.options import add_options, resolve_options
from pytest_test_observer.reporter import ClickHouseReporter, parse_url
from pytest_test_observer.reports import (
    extract_diagnostics,
    is_worker_crash,
    map_status,
)
from pytest_test_observer.schema import SchemaError, validate_table_base, validate_table_name

_real_time = time.time
_real_monotonic = time.monotonic
_real_datetime = datetime
_BASE_WALL, _BASE_MONO = _real_time(), _real_monotonic()

_USER_PROP_MARKERS = "_test_observer_markers"
_USER_PROP_ALLURE = "_test_observer_allure"
_USER_PROP_TIMING = "_test_observer_timing"
_USER_PROP_EVENTS = "_test_observer_events"
_USER_PROP_REPORT_ID = "_test_observer_report_id"
_USER_PROP_ORDER = "_test_observer_report_order"
_USER_PROP_DIAG = "_test_observer_diagnostics"
_USER_PROP_WASXFAIL = "_test_observer_wasxfail"
_OBSERVER_PROP_PREFIX = "_test_observer_"
_EVENTS_STASH_KEY: pytest.StashKey[list] = pytest.StashKey()
_REPORT_IDS_STASH_KEY: pytest.StashKey[list[str]] = pytest.StashKey()
_PLUGIN_STASH_KEY: pytest.StashKey[ObserverPlugin] = pytest.StashKey()


def _now_epoch() -> float:
    return _BASE_WALL + (_real_monotonic() - _BASE_MONO)


def _now_utc() -> datetime:
    try:
        return _real_datetime.fromtimestamp(_now_epoch(), tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return _real_datetime.now(timezone.utc)


def pytest_addoption(parser: pytest.Parser) -> None:
    add_options(parser)


def pytest_configure(config: pytest.Config) -> None:
    opts = resolve_options(config)
    if not opts["ch_url"]:
        return
    send_from = str(opts["ch_send_from"]).strip().lower()
    if send_from not in ("any", "ci", "never", "off"):
        raise pytest.UsageError(
            "[pytest-test-observer] ch_send_from must be 'any', 'ci', or 'never'"
        )
    if send_from in ("never", "off"):
        return
    if send_from == "ci" and not is_ci():
        return
    _validate_connection_opts(opts)
    _validate_delivery_opts(opts)
    directory = Path(opts["observer_buffer_dir"] or buffer.buffer_dir()).expanduser()
    if not directory.is_absolute():
        directory = config.invocation_params.dir / directory
    opts["observer_buffer_dir"] = str(directory.resolve())
    plugin = ObserverPlugin(config, opts)
    config.stash[_PLUGIN_STASH_KEY] = plugin
    config.pluginmanager.register(plugin, "test_observer_plugin")


def _validate_connection_opts(opts: Mapping[str, object]) -> None:
    """Reject unusable connection settings before the first test runs."""
    try:
        validate_table_base(str(opts["ch_table"]))
        validate_table_name(str(opts["ch_db"]), label="ch_db")
    except SchemaError as exc:
        raise pytest.UsageError(f"[pytest-test-observer] {exc}") from exc
    try:
        parse_url(str(opts["ch_url"]))
    except ValueError as exc:
        raise pytest.UsageError(
            "[pytest-test-observer] invalid ch_url: "
            "expected host, host:port or http(s)://host:port without credentials or path"
        ) from exc


def _validate_delivery_opts(opts: dict) -> None:
    try:
        parse_bool(opts["ch_auto_migrate"], "ch_auto_migrate")
        parse_bool(opts["custom_events"], "custom_events")
    except ValueError as exc:
        raise pytest.UsageError(f"[pytest-test-observer] {exc}") from exc

    for name, cast in (
        ("observer_batch_size", int),
        ("observer_batch_bytes", int),
        ("observer_flush_interval", float),
        ("observer_flush_timeout", float),
    ):
        try:
            value = cast(opts[name])
            if not math.isfinite(value) or value <= 0:
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise pytest.UsageError(
                f"[pytest-test-observer] {name} must be a positive finite number"
            ) from None


def pytest_unconfigure(config: pytest.Config) -> None:
    plugin = config.stash.get(_PLUGIN_STASH_KEY, None)
    if plugin is not None and config.pluginmanager.is_registered(plugin):
        if plugin.delivery is not None:
            plugin.delivery.close(0)
        config.pluginmanager.unregister(plugin)
        del config.stash[_PLUGIN_STASH_KEY]


class ObserverPlugin:
    def __init__(self, config: pytest.Config, opts: dict) -> None:
        global _BASE_WALL, _BASE_MONO
        _BASE_WALL, _BASE_MONO = _real_time(), _real_monotonic()
        self.config = config
        self.opts = opts
        self.is_worker = hasattr(config, "workerinput")
        self.run_id = os.environ.get("PYTEST_OBSERVER_RUN_ID") or str(uuid.uuid4())
        self.context: Mapping[str, object] = detect_ci_context() if not self.is_worker else {}
        self.delivery: Delivery | None = None
        self.events_enabled = as_bool(opts["custom_events"], default=False)
        self._attempts: dict[str, int] = {}
        self._completed_attempts: set[str] = set()
        self._event_sequences: dict[tuple[str, int], int] = {}
        self._report_order = 0
        self._last_report_order: dict[tuple[str, int], int] = {}
        self._report_meta: dict[str, dict[str, Any]] = {}

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: pytest.Item | None):
        try:
            yield
        finally:
            report_ids = item.stash.get(_REPORT_IDS_STASH_KEY, None)
            if report_ids is not None:
                for report_id in report_ids:
                    self._report_meta.pop(report_id, None)
                del item.stash[_REPORT_IDS_STASH_KEY]

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        outcome = yield
        report = outcome.get_result()
        self._report_order += 1
        markers = sorted({m.name for m in item.iter_markers() if not m.name.startswith("allure_")})
        allure_meta = extract_allure_meta(item)
        wasxfail = getattr(report, "wasxfail", None)
        diagnostics = extract_diagnostics(report, call, wasxfail=wasxfail)
        report_id = uuid.uuid4().hex
        meta: dict[str, Any] = {
            _USER_PROP_ORDER: self._report_order,
            _USER_PROP_REPORT_ID: report_id,
            _USER_PROP_MARKERS: markers,
            _USER_PROP_ALLURE: allure_meta,
            _USER_PROP_TIMING: (getattr(call, "start", None), getattr(call, "stop", None)),
            _USER_PROP_DIAG: diagnostics,
        }
        if wasxfail is not None:
            meta[_USER_PROP_WASXFAIL] = str(wasxfail)
        if _EVENTS_STASH_KEY in item.stash:
            recorded = item.stash[_EVENTS_STASH_KEY]
            meta[_USER_PROP_EVENTS] = list(recorded)
            recorded.clear()
            if report.when == "teardown":
                del item.stash[_EVENTS_STASH_KEY]
        if self.is_worker:
            for key, value in meta.items():
                report.user_properties.append((key, value))
        else:
            self._report_meta[report_id] = meta
            item.stash.setdefault(_REPORT_IDS_STASH_KEY, []).append(report_id)
            report.user_properties.append((_USER_PROP_REPORT_ID, report_id))

    def pytest_runtest_logstart(self, nodeid: str, location: tuple) -> None:
        self._report_order = 0

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if self.is_worker:
            return
        prop_meta = _extract_and_strip_observer_props(report)
        report_id = str(prop_meta.get(_USER_PROP_REPORT_ID, ""))
        stored_meta = self._report_meta.get(report_id) if report_id else None
        meta: dict[str, Any] = {**(stored_meta or {}), **prop_meta}
        if not _should_record(report):
            return

        worker = _worker_id(report)
        dist_each = getattr(self.config.option, "dist", None) == "each"
        execution_id = f"{worker}:{report.nodeid}" if dist_each else report.nodeid

        attempt = self._attempts.get(execution_id, 0)
        if execution_id in self._completed_attempts and (
            report.when == "setup" or is_worker_crash(report)
        ):
            prev_key = (execution_id, attempt)
            self._event_sequences.pop(prev_key, None)
            self._last_report_order.pop(prev_key, None)
            attempt += 1
            self._completed_attempts.discard(execution_id)
        reported_attempt = getattr(report, "rerun", None)
        if type(reported_attempt) is int:
            attempt = max(attempt, reported_attempt)
        self._attempts[execution_id] = attempt

        key = (execution_id, attempt)
        order = int(meta.get(_USER_PROP_ORDER, 0) or 0) or self._last_report_order.get(key, 0) + 1
        self._last_report_order[key] = max(self._last_report_order.get(key, 0), order)

        self._collect_events(report, attempt, execution_id, events=meta.get(_USER_PROP_EVENTS))
        markers, allure_meta, timing = _read_report_meta(meta)
        wasxfail = meta.get(_USER_PROP_WASXFAIL, getattr(report, "wasxfail", None))
        diagnostics = meta.get(_USER_PROP_DIAG)
        if not (isinstance(diagnostics, (tuple, list)) and len(diagnostics) == 2):
            diagnostics = extract_diagnostics(report, wasxfail=wasxfail)
        if tuple(diagnostics) == ("", "") and (report.failed or report.outcome == "rerun"):
            diagnostics = extract_diagnostics(report, wasxfail=wasxfail)

        self._submit(
            "results",
            _build_row(
                report=report,
                run_id=self.run_id,
                markers=markers,
                allure_meta=allure_meta,
                timing=timing,
                context=self.context,
                attempt=attempt,
                execution_id=execution_id,
                report_order=order,
                wasxfail=wasxfail,
                diagnostics=diagnostics,
            ),
        )
        if report.when == "teardown" or is_worker_crash(report):
            self._completed_attempts.add(execution_id)

    def _collect_events(
        self,
        report: pytest.TestReport,
        attempt: int = 0,
        execution_id: str = "",
        events: list[dict] | None = None,
    ) -> None:
        if not self.events_enabled or not events:
            return
        sequence_key = (execution_id, attempt)
        rows: list[dict] = []
        for ev in events:
            seq = self._event_sequences.get(sequence_key, 0)
            self._event_sequences[sequence_key] = seq + 1
            rows.append(
                {
                    "run_id": self.run_id,
                    "execution_id": sanitize_utf8(execution_id),
                    "nodeid": sanitize_utf8(str(report.nodeid)),
                    "attempt": attempt,
                    "timestamp": _real_datetime.fromtimestamp(ev["ts"], tz=timezone.utc),
                    "seq": seq,
                    "event_name": ev["name"],
                    "payload": ev["payload"],
                }
            )
        if rows:
            self._submit_many("events", rows)

    def _ensure_delivery(self) -> Delivery:
        if self.delivery is None:
            flush_timeout = float(self.opts["observer_flush_timeout"])
            reporter = ClickHouseReporter(
                url=self.opts["ch_url"],
                user=self.opts["ch_user"],
                password=self.opts["ch_password"],
                db=self.opts["ch_db"],
                table=self.opts["ch_table"],
                auto_migrate=as_bool(self.opts["ch_auto_migrate"], default=True),
                connect_timeout=min(5, max(1, math.ceil(flush_timeout))),
                send_receive_timeout=max(1, math.ceil(flush_timeout)),
            )
            directory = self.opts.get("observer_buffer_dir")
            self.delivery = Delivery(
                reporter,
                self.run_id,
                batch_size=int(self.opts["observer_batch_size"]),
                batch_bytes=int(self.opts["observer_batch_bytes"]),
                interval=float(self.opts["observer_flush_interval"]),
                directory=Path(directory).expanduser() if directory else None,
            )
        return self.delivery

    def _submit(self, kind: str, row: dict) -> None:
        try:
            self._ensure_delivery().add(kind, row)
        except Exception as exc:
            warn(f"[pytest-test-observer] collection failed ({type(exc).__name__}); 1 rows lost")

    def _submit_many(self, kind: str, rows: list[dict]) -> None:
        if not rows:
            return
        try:
            self._ensure_delivery().add_many(kind, rows)
        except Exception as exc:
            warn(
                f"[pytest-test-observer] collection failed ({type(exc).__name__}); "
                f"{len(rows)} rows lost"
            )

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if self.is_worker or self.delivery is None:
            return
        try:
            self.delivery.close(float(self.opts["observer_flush_timeout"]))
        except Exception as exc:
            warn(f"[pytest-test-observer] flush failed unexpectedly: {type(exc).__name__}")

    def pytest_terminal_summary(self, terminalreporter) -> None:
        if self.delivery is None:
            return
        try:
            terminalreporter.write_line(self.delivery.summary())
            pending = self.delivery.pending_rows()
            if self.delivery.last_error and (pending > 0 or self.delivery.lost > 0):
                terminalreporter.write_line(f"Observer warning: {self.delivery.last_error}")
            if pending > 0:
                endpoint = self.delivery.destination.get("endpoint") or self.opts.get("ch_url")
                terminalreporter.write_line(
                    f"Replay: pytest-test-observer-replay {shlex.quote(str(self.delivery.directory))} "
                    f"--ch-url={shlex.quote(str(endpoint))} (credentials via environment)"
                )
        except Exception as exc:
            warn(
                f"[pytest-test-observer] summary failed ({type(exc).__name__}); "
                "delivery state is unavailable"
            )


def _should_record(report: pytest.TestReport) -> bool:
    return is_worker_crash(report) or report.when in ("setup", "call", "teardown")


def _extract_and_strip_observer_props(report: pytest.TestReport) -> dict[str, Any]:
    user_props = getattr(report, "user_properties", None)
    if not user_props:
        return {}
    extracted: dict[str, Any] = {}
    kept: list[tuple[str, Any]] = []
    stripped = False
    for entry in user_props:
        if (
            isinstance(entry, tuple)
            and len(entry) == 2
            and isinstance(entry[0], str)
            and entry[0].startswith(_OBSERVER_PROP_PREFIX)
        ):
            extracted[entry[0]] = entry[1]
            stripped = True
        else:
            kept.append(entry)
    if stripped and isinstance(user_props, list):
        user_props[:] = kept
    return extracted


def _to_epoch_ms(value: object) -> int:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    ):
        return int(value * 1000)
    return 0


def _build_row(
    *,
    report,
    run_id,
    markers,
    allure_meta,
    timing,
    context,
    attempt=0,
    execution_id="",
    report_order=0,
    wasxfail=None,
    diagnostics=None,
) -> dict:
    started, finished = timing
    if started is None:
        started = getattr(report, "start", None)
    if finished is None:
        finished = getattr(report, "stop", None)
    started_at = _to_epoch_ms(started)
    finished_at = _to_epoch_ms(finished)
    if started_at > 0 and finished_at > 0 and finished_at < started_at:
        finished_at = started_at
    if diagnostics is None:
        error_type, error_message = extract_diagnostics(report, wasxfail=wasxfail)
    else:
        error_type, error_message = str(diagnostics[0]), str(diagnostics[1])
    duration = float(report.duration)
    if not math.isfinite(duration) or duration < 0:
        duration = 0.0
    return {
        "run_id": run_id,
        "execution_id": sanitize_utf8(str(execution_id)),
        "attempt": attempt,
        "report_order": report_order,
        "report_kind": "subtest" if type(report).__name__.lower() == "subtestreport" else "phase",
        "timestamp": _now_utc(),
        "started_at": started_at,
        "finished_at": finished_at,
        "nodeid": sanitize_utf8(str(report.nodeid)),
        "status": map_status(report, wasxfail=wasxfail),
        "when_phase": "worker_crash" if is_worker_crash(report) else report.when,
        "duration": duration,
        "error_type": error_type,
        "error_message": error_message,
        "markers": [sanitize_utf8(str(m)) for m in markers],
        "worker_id": sanitize_utf8(_worker_id(report)),
        "ci_provider": sanitize_utf8(str(context.get("ci_provider", ""))),
        "ci_run_id": sanitize_utf8(str(context.get("ci_run_id", ""))),
        "git_commit": sanitize_utf8(str(context.get("git_commit", ""))),
        "git_branch": sanitize_utf8(str(context.get("git_branch", ""))),
        "allure_id": sanitize_utf8(str(allure_meta.get("allure_id", ""))),
        "allure_title": sanitize_utf8(str(allure_meta.get("title", ""))),
        "allure_severity": sanitize_utf8(str(allure_meta.get("severity", ""))),
        "allure_labels": {
            sanitize_utf8(str(k)): [sanitize_utf8(str(v)) for v in vs]
            for k, vs in allure_meta.get("labels", {}).items()
        },
        "allure_links": [
            tuple(sanitize_utf8(str(part)) for part in link)
            for link in allure_meta.get("links", [])
        ],
    }


def _read_report_meta(meta: Mapping[str, Any]) -> tuple[list, AllureMeta, tuple]:
    markers = list(meta.get(_USER_PROP_MARKERS, []))
    allure_meta: AllureMeta = meta.get(_USER_PROP_ALLURE) or empty_allure_meta()
    timing: tuple = meta.get(_USER_PROP_TIMING, (None, None))
    return markers, allure_meta, timing


@pytest.fixture
def record_event(request: pytest.FixtureRequest):
    events: list[dict] = []
    observer = request.config.stash.get(_PLUGIN_STASH_KEY, None)
    enabled = observer is not None and observer.events_enabled
    if enabled:
        request.node.stash[_EVENTS_STASH_KEY] = events

    def _record(name: str, payload: dict[str, str] | None = None) -> None:
        validate_event_input(name, payload)
        if not enabled:
            return
        events.append(
            {
                "name": sanitize_utf8(name),
                "payload": {sanitize_utf8(k): sanitize_utf8(v) for k, v in (payload or {}).items()},
                "ts": _now_epoch(),
            }
        )

    yield _record


def _worker_id(report: pytest.TestReport) -> str:
    try:
        gw_id = report.node.gateway.id
    except AttributeError:
        gw_id = getattr(report, "worker_id", None)
    return str(gw_id) if gw_id else "master"
