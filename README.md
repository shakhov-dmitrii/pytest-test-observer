# pytest-test-observer

[![PyPI - Version](https://img.shields.io/pypi/v/pytest-test-observer.svg?logo=pypi&logoColor=white)](https://pypi.org/project/pytest-test-observer/)
[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/pytest-test-observer.svg?logo=python&logoColor=white)](https://pypi.org/project/pytest-test-observer/)
[![CI](https://github.com/shakhov-dmitrii/pytest-test-observer/actions/workflows/ci.yml/badge.svg)](https://github.com/shakhov-dmitrii/pytest-test-observer/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-Grafana-F46800?logo=grafana&logoColor=white)](https://shakhovdmitrii.grafana.net/public-dashboards/d2e5b2c148664cebaeeec986f18351e1)

An easy-to-use pytest plugin to take your test observability to the next level. Compatible with `allure-pytest`.

[![pytest-test-observer Grafana Overview dashboard](image.png)](https://shakhovdmitrii.grafana.net/public-dashboards/d2e5b2c148664cebaeeec986f18351e1)

**Live demo (real ClickHouse + CI data):** [Overview](https://shakhovdmitrii.grafana.net/public-dashboards/d2e5b2c148664cebaeeec986f18351e1) · [Failure analysis](https://shakhovdmitrii.grafana.net/public-dashboards/e98b113eef2a47e98f2c33164edf4196) · [Test detail](https://shakhovdmitrii.grafana.net/public-dashboards/cc26c3437abf41aeaa7858d6c26ab78c)

## Install

```bash
pip install pytest-test-observer
# or: uv add pytest-test-observer
```

Requires Python 3.10+, pytest 7+, and clickhouse-connect 0.15.1+.

For Allure support, install the `allure` extra:

```bash
pip install "pytest-test-observer[allure]"
# or: uv add "pytest-test-observer[allure]"
```

### From source

```bash
# add the git version as a dependency
uv add git+https://github.com/shakhov-dmitrii/pytest-test-observer

# or develop inside a clone
git clone https://github.com/shakhov-dmitrii/pytest-test-observer
cd pytest-test-observer && uv sync
```

## Quick start

1. Start a local ClickHouse **and Grafana**:

   ```bash
   docker compose up -d
   ```

   This brings up:
   - ClickHouse on <http://localhost:8123> (HTTP) and `:9000` (native)
   - Grafana on <http://localhost:3000> (login: `admin` / `admin`) with the ClickHouse datasource and three dashboards pre-loaded.

   Published ports bind to `127.0.0.1` for local development. Run `docker compose up -d` again to apply these bindings to an existing stack.
   Configure authentication before exposing this stack to other machines.

2. Run your tests with the ClickHouse URL:

   ```bash
   pytest --ch-url=localhost:8123 --ch-table=pytest_results
   ```

3. Inspect the rows - either via SQL:

   ```bash
   docker exec -it pytest-test-observer-clickhouse clickhouse-client \
     -q "SELECT nodeid, when_phase, status, duration, ci_provider FROM default.pytest_results_current ORDER BY timestamp DESC LIMIT 20 FORMAT PrettyCompact"
   ```

   or in the provisioned Grafana dashboards (read-only from `./grafana/dashboards`):
   - **Overview:** <http://localhost:3000/d/pytest-test-observer-overview>
   - **Failure analysis (top errors, trends & phases):** <http://localhost:3000/d/pytest-test-observer-failure-analysis>
   - **Test detail (drill-down & custom events):** <http://localhost:3000/d/pytest-test-observer-test-detail>

If `--ch-url` is not provided, it does nothing and adds no overhead.

## Configuration

Every connection setting can be supplied three ways, resolved in this order (highest priority first):

1. **CLI flag** - `pytest --ch-url=...`
2. **Environment variable** - `PYTEST_OBSERVER_CH_URL=...`
3. **pyproject.toml** - `ch_url = "..."` under `[tool.pytest.ini_options]` (or any other pytest config file)
4. Built-in default

| CLI flag           | Env var                          | Ini key (`pyproject.toml`) | Default          |
| ------------------ | -------------------------------- | -------------------------- | ---------------- |
| `--ch-url`         | `PYTEST_OBSERVER_CH_URL`         | `ch_url`                   | none             |
| `--ch-user`        | `PYTEST_OBSERVER_CH_USER`        | `ch_user`                  | `default`        |
| `--ch-password`    | `PYTEST_OBSERVER_CH_PASSWORD`    | `ch_password`              | `""`             |
| `--ch-db`          | `PYTEST_OBSERVER_CH_DB`          | `ch_db`                    | `default`        |
| `--ch-table`       | `PYTEST_OBSERVER_CH_TABLE`       | `ch_table`                 | `pytest_results` |
| `--ch-send-from`   | `PYTEST_OBSERVER_CH_SEND_FROM`   | `ch_send_from`             | `any`            |
| `--ch-auto-migrate`| `PYTEST_OBSERVER_CH_AUTO_MIGRATE`| `ch_auto_migrate`          | `true`           |
| `--custom-events`  | `PYTEST_OBSERVER_CUSTOM_EVENTS`  | `custom_events`            | `false`          |

For batching, flush timeout, and fallback buffer settings (`--observer-batch-size`, `--observer-batch-bytes`, `--observer-flush-interval`, `--observer-flush-timeout`, `--observer-buffer-dir`), see [Batching and fallback buffering](#batching-and-fallback-buffering).

### `--ch-send-from`: where rows come from

- `any` (default) - send for both local and CI runs.
- `ci` - only send when a provider-specific CI sentinel is set (`GITHUB_ACTIONS`, `GITLAB_CI`, `CIRCLECI`, or `JENKINS_URL`).
- `never` (or `off`) - disable sending rows while keeping the rest of the configuration intact.

### `--ch-auto-migrate`: schema migrations across plugin versions

When a new plugin version adds columns, the plugin auto-applies `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` for each missing column. Existing rows get the column's default value. Old data doesn't change.

`ch_auto_migrate = false` disables all schema and view DDL: table creation, additive column migrations, and view creation/updates. When the v2 tables (`{base}_v2`, `{base}_events_v2`) and read views (`{base}_current`, `{base}_events_current`) are pre-provisioned with the expected columns, runtime flushes execute zero DDL commands and require only `SELECT` (on `system.tables` / `system.columns` and view targets) plus `INSERT` permissions. If any table, column, or view is missing or a column type is incompatible, the plugin logs the required DDL and spools the batch to disk.

### Example: defaults into `pyproject.toml`

```toml
[tool.pytest.ini_options]
ch_url   = "clickhouse.internal:8123"
ch_db    = "ci_metrics"
ch_table = "pytest_results"
```

Then a plain `pytest` picks them up - no flags, no env vars.

### Example: CI secret via env var

```yaml
# GitHub Actions
- run: pytest
  env:
    PYTEST_OBSERVER_CH_URL: ${{ secrets.CLICKHOUSE_URL }}
    PYTEST_OBSERVER_CH_PASSWORD: ${{ secrets.CLICKHOUSE_PASSWORD }}
```

### Other environment variables

| Variable                    | Effect                                                           |
| --------------------------- | ---------------------------------------------------------------- |
| `PYTEST_OBSERVER_RUN_ID`    | Override the auto-generated `run_id` (UUID) for the session      |
| `XDG_CACHE_HOME`            | Base directory for the disk-buffer fallback                      |

## ClickHouse schema

The table is auto-created on first flush:

```sql
CREATE TABLE IF NOT EXISTS pytest_results_v2 (
    record_id          String,
    run_id             String,
    execution_id       String,
    attempt            UInt32,
    report_order       UInt64,
    report_kind        LowCardinality(String),
    timestamp          DateTime64(3),
    started_at         UInt64,
    finished_at        UInt64,
    nodeid             String,
    status             LowCardinality(String),
    when_phase         LowCardinality(String),
    duration           Float64,
    error_type         LowCardinality(String),
    error_message      String,
    markers            Array(String),
    worker_id          LowCardinality(String),
    ci_provider        LowCardinality(String),
    ci_run_id          String,
    git_commit         String,
    git_branch         String,
    allure_id          String,
    allure_title       String,
    allure_severity    LowCardinality(String),
    allure_labels      Map(String, Array(String)),
    allure_links       Array(Tuple(String, String, String))
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(timestamp)
ORDER BY (toStartOfHour(timestamp), run_id, record_id);

CREATE VIEW pytest_results_current AS
SELECT * FROM pytest_results_v2 FINAL;
```

## Allure compatibility

When `allure-pytest` is installed and tests use the standard Allure decorators, the plugin captures:

- Labels (`@allure.feature`, `@allure.story`, `@allure.tag`, `@allure.severity`, `@allure.id`, `@allure.epic`, `@allure.suite`, ...) -> `allure_labels`
- Links (`@allure.link`, `@allure.issue`, `@allure.testcase`) -> `allure_links`
- `@allure.title(...)` -> `allure_title`
- `@allure.severity(...)` -> `allure_severity` (also stored in `allure_labels`)
- `@allure.id(...)` -> `allure_id`

## Custom events

**Custom events are off by default.** Enable them with `--custom-events=true` (or the env / ini equivalent):

```bash
pytest --ch-url=localhost:8123 --custom-events=true
```

```python
def test_order(record_event):
    record_event("inventory", {"sku": "WIDGET-A", "ok": "true"})
    record_event("payment", {"amount": "29.99", "ok": "false"})
    ...
```

- Event names, payload keys and values must be strings; a supplied payload must be a dictionary. Invalid types raise `TypeError` at `record_event()`, and invalid Unicode surrogates are sanitized before delivery. Cast numbers/bools yourself, e.g. `str(latency_ms)`.
- Events are captured from setup, call and teardown, including failed fixtures and reruns. `seq` preserves event order within each attempt.
- The fixture is always defined, so tests using it stay runnable even when the plugin is inactive (no `--ch-url`) or custom events are disabled.

The events table and read view are created with the first results flush, even when custom events are disabled, so dashboard queries can return an empty result:

```sql
CREATE TABLE IF NOT EXISTS pytest_results_events_v2 (
    record_id    String,
    run_id       String,
    execution_id String,
    attempt      UInt32,
    nodeid       String,
    timestamp    DateTime64(3),
    seq          UInt32,
    event_name   LowCardinality(String),
    payload      Map(String, String)
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(timestamp)
ORDER BY (toStartOfHour(timestamp), run_id, record_id);

CREATE VIEW pytest_results_events_current AS
SELECT * FROM pytest_results_events_v2 FINAL;
```

## CI / git context detection

Detected automatically.

| Provider       | Env vars used                                                                        |
| -------------- | -------------------------------------------------------------------------------------|
| GitHub Actions | `GITHUB_ACTIONS`, `GITHUB_RUN_ID`, `GITHUB_SHA`, `GITHUB_HEAD_REF`/`GITHUB_REF_NAME` |
| GitLab CI      | `GITLAB_CI`, `CI_PIPELINE_ID`, `CI_COMMIT_SHA`, `CI_COMMIT_REF_NAME`                 |
| CircleCI       | `CIRCLECI`, `CIRCLE_BUILD_NUM`, `CIRCLE_SHA1`, `CIRCLE_BRANCH`                       |
| Jenkins        | `JENKINS_URL`, `BUILD_ID`/`BUILD_NUMBER`, `GIT_COMMIT`, `GIT_BRANCH`                 |
| Local          | `git rev-parse HEAD` and `git rev-parse --abbrev-ref HEAD` (`ci_provider="local"`)   |

## Reliable delivery and recovery

Every result/event has an immutable UUID `record_id`. `ch_table` is a logical base:
results go to `{base}_v2`, events to `{base}_events_v2`. Read
`{base}_current` and `{base}_events_current`, which use `FINAL` to remove repeated
deliveries immediately. Old `{base}` / `{base}_events` tables are never changed.
Logical table bases ending in `_events` are reserved to prevent results/events
name collisions. Tables use `ReplacingMergeTree` partitioned by `toYYYYMM(timestamp)`
and ordered by `(toStartOfHour(timestamp), run_id, record_id)`, so `FINAL` views
deduplicate retries while preserving partition pruning and time-range filtering.
Querying raw v2 tables without `FINAL` can count duplicates until merges finish.

Delivery is at least once: every INSERT requests `wait_for_async_insert=1`, and
stable `record_id` UUIDs make retries harmless in the `*_current` read views.
All setup, call, teardown, and xdist `worker_crash` reports are saved.

Expected failures (`@pytest.mark.xfail` / `pytest.xfail`) record as `xfail`,
non-strict unexpected passes record as `xpass`, and strict unexpected passes
(`strict=True`) record as `failed` (`error_type = 'XPassStrict'`). Failed,
broken, and `xfail` reports capture bounded UTF-8 `error_type` (up to 256 chars)
and `error_message` (up to 2048 chars). Aggregation across phases and retries is
left to downstream SQL (see the [example queries](#example-queries) below and the Grafana dashboards).

### Batching and fallback buffering

Settings use the same CLI > environment > ini > default precedence:

| CLI | Environment | Ini | Default |
| --- | --- | --- | --- |
| `--observer-batch-size` | `PYTEST_OBSERVER_BATCH_SIZE` | `observer_batch_size` | `500` |
| `--observer-batch-bytes` | `PYTEST_OBSERVER_BATCH_BYTES` | `observer_batch_bytes` | `8388608` |
| `--observer-flush-interval` | `PYTEST_OBSERVER_FLUSH_INTERVAL` | `observer_flush_interval` | `5` seconds |
| `--observer-flush-timeout` | `PYTEST_OBSERVER_FLUSH_TIMEOUT` | `observer_flush_timeout` | `10` seconds |
| `--observer-buffer-dir` | `PYTEST_OBSERVER_BUFFER_DIR` | `observer_buffer_dir` | XDG cache path |

- Reports are batched in memory and sent asynchronously by a background thread
  whenever row count, byte threshold, or flush interval is reached.
- On network/ClickHouse failure or session-end timeout, unsent batches are spooled
  atomically to disk as versioned JSONL files for later replay.
- Telemetry diagnostics use the `pytest_test_observer` logger (never mutating warning
  filters) and never alter pytest's exit code.
- The terminal summary reports `sent`, `pending` (spooled to disk), `lost`, `run_id`,
  and a copy-pasteable replay command when batches are pending.

### Replaying saved batches

Failed batches are stored under:

```text
$XDG_CACHE_HOME/pytest-test-observer/session-<uuid>/<batch-uuid>.jsonl
# ~/.cache is used when XDG_CACHE_HOME is unset
```

```bash
pytest-test-observer-replay --ch-url=localhost:8123
pytest-test-observer-replay /path/to/spool --ch-url=localhost:8123
pytest-test-observer-replay --dry-run
# or via module invocation:
python -m pytest_test_observer.replay --ch-url=localhost:8123
```

Database and logical table come from each file's header unless explicitly supplied.
Destination mismatches are rejected unless `--override-destination` is passed.
Use `--keep` to retain files after replay, or `--allow-legacy` (with `--ch-db` and `--ch-table`) to replay headerless JSONL files from `0.2.0`.

### Migrating existing 0.2.0 ClickHouse history

Existing v1 tables (`{base}` and `{base}_events`) remain untouched. If you want to copy historical rows into the new v2 tables, run a one-time ClickHouse `INSERT ... SELECT` after the v2 tables are created (supplying `generateUUIDv4()` for `record_id`).

### Preserve the queue on ephemeral CI runners

Use a dedicated directory and upload it even when tests fail. Download that artifact into a later job with ClickHouse access and run replay there. The local queue cannot survive deletion of the runner's disk by itself.

```yaml
- run: pytest
  env:
    PYTEST_OBSERVER_CH_URL: ${{ secrets.CLICKHOUSE_URL }}
    PYTEST_OBSERVER_CH_PASSWORD: ${{ secrets.CLICKHOUSE_PASSWORD }}
    PYTEST_OBSERVER_BUFFER_DIR: observer-spool
- uses: actions/upload-artifact@v4
  if: always()
  with:
    name: observer-spool
    path: observer-spool
    if-no-files-found: ignore
```

## Example queries

```sql
-- Top 10 flakiest tests (failed on an earlier attempt, passed on final attempt) in the last 30 days
WITH attempts AS (
    SELECT
        run_id, nodeid, execution_id, attempt,
        multiIf(
            countIf(status = 'broken') > 0, 'broken',
            countIf(status = 'failed') > 0, 'failed',
            countIf(status = 'passed' AND when_phase = 'call' AND report_kind != 'subtest') > 0, 'passed',
            'other'
        ) AS status
    FROM pytest_results_current
    WHERE timestamp > now() - INTERVAL 30 DAY
    GROUP BY run_id, nodeid, execution_id, attempt
),
tests AS (
    SELECT
        run_id, nodeid, execution_id,
        (countIf(status IN ('failed', 'broken')) > 0 AND argMax(status, attempt) = 'passed') AS is_flaky
    FROM attempts
    GROUP BY run_id, nodeid, execution_id
)
SELECT
    nodeid,
    countIf(is_flaky) AS flaky_runs,
    count() AS total,
    flaky_runs / total AS flakiness
FROM tests
GROUP BY nodeid
HAVING total >= 10 AND flaky_runs > 0
ORDER BY flakiness DESC
LIMIT 10;

-- Slowest 10 tests (median total duration across phases, passed call)
SELECT
    nodeid,
    quantileExact(0.5)(duration) AS p50_seconds,
    count() AS runs
FROM (
    SELECT
        run_id, nodeid, execution_id, attempt,
        sumIf(duration, report_kind != 'subtest') AS duration
    FROM pytest_results_current
    WHERE timestamp > now() - INTERVAL 7 DAY
    GROUP BY run_id, nodeid, execution_id, attempt
    HAVING countIf(status IN ('failed', 'broken')) = 0
       AND countIf(status = 'passed' AND when_phase = 'call' AND report_kind != 'subtest') > 0
)
GROUP BY nodeid
ORDER BY p50_seconds DESC
LIMIT 10;

-- Top failure reasons in the last 7 days
SELECT
    error_type,
    count() AS failed_reports,
    countDistinct(nodeid) AS affected_tests,
    argMax(error_message, timestamp) AS sample_message
FROM pytest_results_current
WHERE timestamp > now() - INTERVAL 7 DAY
  AND status IN ('failed', 'broken')
  AND error_type != ''
GROUP BY error_type
ORDER BY failed_reports DESC
LIMIT 10;
```

## License

This project is licensed under the MIT License.
See the LICENSE file for details.
