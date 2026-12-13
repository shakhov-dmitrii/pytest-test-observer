# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-13

### Added

- Failure diagnostics (`error_type`, `error_message`) across result rows and Grafana dashboards, plus a new **Failure analysis** dashboard
- Distinct `xfail` and `xpass` statuses across collection and dashboards (strict `XPASS` is recorded as `failed` / `XPassStrict`)
- `pytest-test-observer-replay` CLI command for replaying buffered JSONL batches
- Terminal summary reporting (`sent`, `pending`, `lost`, `run_id`, and replay command when batches are pending)
- `--ch-send-from=never` (or `off`) to disable sending without removing configuration
- Background batching and spooling options (`--observer-batch-size`, `--observer-batch-bytes`, `--observer-flush-interval`, `--observer-flush-timeout`, `--observer-buffer-dir`)

### Changed

- Require Python 3.10+ and `clickhouse-connect>=0.15.1`
- Store results and events in v2 `ReplacingMergeTree` tables (`{base}_v2`, `{base}_events_v2`) with `FINAL` read views (`{base}_current`, `{base}_events_current`); dashboards now query these views and support a `$db` selector
- Record all test phases (`setup`, `call`, `teardown`, plus xdist `worker_crash`) with attempt metadata so dashboards and queries distinguish final outcomes, retries, fixture timing, and flakes
- Deliver reports via a background batching thread with atomic on-disk spooling on failure or timeout
- Validate connection and delivery settings during `pytest_configure` instead of failing at session end
- Skip all DDL when `ch_auto_migrate=false` and target tables/views already exist (enabling least-privilege `SELECT` + `INSERT` CI users); reserve `_events` table suffixes
- Hex-encode Grafana selector values for safe drill-down URLs (recreate old bookmarks after upgrading) and pin the local Compose stack to Grafana 13.2.5 / ClickHouse datasource 4.23.4
- Bumped PyPI development status from Alpha to Beta

### Fixed

- Telemetry or storage failures never alter pytest's exit code
- Log diagnostics via the `pytest_test_observer` logger instead of warnings so `filterwarnings = error` is unaffected
- Wait for async ClickHouse inserts before acknowledging batches so retries deduplicate cleanly
- Deduplicate repeated Allure labels/links on async tests and strip internal `_test_observer_*` properties from `--junitxml`
- Validate `record_event()` names and UTF-8 string payloads at call time
- Fixed Overview dashboard "Pass rate %" stat panel formatting

### Security

- Redact raw backend exception messages in logs and reject ClickHouse URLs with embedded credentials without echoing secrets
- Bind local Docker Compose ports to `127.0.0.1` and enforce patched `urllib3`/`certifi` floors in `uv.lock`

## [0.2.0] - 2026-06-13

### Added

- Custom events: record diagnostic key/value events from a test with the new `record_event` fixture, written to a companion `{ch_table}_events` table, buffered to disk on failure and replayable like result rows. Off by default — enable with `--custom-events=true` (or env / `pyproject.toml`)
- "Events for this test" panel on the test-detail Grafana dashboard
- "Cross-run flaky tests" panel on the overview dashboard
- `unknown` test status surfaced in the dashboard status breakdowns

### Changed

- Replay type-matching is now whitespace-robust and raises on an unregistered column type instead of silently backfilling an empty string
- Reworked the README install instructions (unpinned, `pip` and `uv` shown together) and added a Custom events section
- Slimmed the custom-events example to a few deterministic cases

### Fixed

- Schema migration no longer treats `String` vs `LowCardinality(String)` / `Nullable(...)` as incompatible — these are insert-compatible in ClickHouse, and the old behavior aborted every flush against such tables
- Overview run-duration stats (median / p90 / pipeline) no longer skewed by rows with a missing start time

### Security

- `ch_table` is validated as a plain SQL identifier before interpolation into `CREATE` / `ALTER` DDL

## [0.1.1] - 2026-05-23

### Added

- PyPI classifiers to `pyproject.toml` (license, Python versions, `Framework :: Pytest`)
- New widgets to the Grafana overview dashboard
- Smoke replay tests for better integration coverage
- Pre-commit hooks with `ruff` for linting and formatting
- `SECURITY.md` with vulnerability reporting policy
- `CODE_OF_CONDUCT.md`
- GitHub issue templates

### Fixed

- CI workflow permissions for publish and test jobs

## [0.1.0] - 2026-05-17

### Added

- Initial implementation of the pytest plugin
- ClickHouse integration for storing test execution events
- Allure optional integration (`allure-pytest`)
- Grafana overview dashboard
- `pytest11` entry point registration

[0.3.0]: https://github.com/shakhov-dmitrii/pytest-test-observer/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/shakhov-dmitrii/pytest-test-observer/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/shakhov-dmitrii/pytest-test-observer/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/shakhov-dmitrii/pytest-test-observer/releases/tag/v0.1.0
