"""Contract tests for the Grafana dashboard JSON definitions."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

DASHBOARDS_DIR = Path(__file__).resolve().parent.parent / "grafana" / "dashboards"

DASHBOARD_SPECS = [
    ("pytest-test-observer-overview.json", "pytest-test-observer-overview"),
    ("pytest-test-observer-test-detail.json", "pytest-test-observer-test-detail"),
    ("pytest-test-observer-failure-analysis.json", "pytest-test-observer-failure-analysis"),
]

RECOGNIZED_VIEW_SUFFIXES = {
    "_current",
    "_events_current",
}

TABLE_REF_RE = re.compile(r"\$\{db\}\.\$\{table\}(_[A-Za-z0-9_]+)")


def _load_dashboard(filename: str) -> dict[str, Any]:
    return json.loads((DASHBOARDS_DIR / filename).read_text(encoding="utf-8"))


def _iter_panels(panels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    for panel in panels:
        flattened.append(panel)
        if panel.get("panels"):
            flattened.extend(_iter_panels(panel["panels"]))
    return flattened


def _iter_panel_targets(dashboard: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [
        (panel, target)
        for panel in _iter_panels(dashboard.get("panels", []))
        for target in panel.get("targets", [])
    ]


def _panel_by_id(dashboard: dict[str, Any], panel_id: int) -> dict[str, Any]:
    for panel in _iter_panels(dashboard.get("panels", [])):
        if panel.get("id") == panel_id:
            return panel
    raise AssertionError(f"Panel id={panel_id} not found")


def _var_by_name(dashboard: dict[str, Any], name: str) -> dict[str, Any]:
    for var in dashboard.get("templating", {}).get("list", []):
        if var.get("name") == name:
            return var
    raise AssertionError(f"Template variable {name!r} not found")


@pytest.mark.parametrize(("filename", "expected_uid"), DASHBOARD_SPECS)
def test_dashboard_json_and_uid(filename: str, expected_uid: str) -> None:
    dashboard = _load_dashboard(filename)
    assert dashboard["uid"] == expected_uid
    assert dashboard.get("panels"), f"{filename} has no panels"


@pytest.mark.parametrize(("filename", "_expected_uid"), DASHBOARD_SPECS)
def test_panel_queries_use_templated_views_and_time_filter(
    filename: str, _expected_uid: str
) -> None:
    dashboard = _load_dashboard(filename)
    targets = _iter_panel_targets(dashboard)
    assert targets, f"{filename} has no panel targets"

    for panel, target in targets:
        raw_sql = target["rawSql"]
        panel_label = f"{filename} panel {panel.get('id')} ({panel.get('title')})"

        assert "default." not in raw_sql, f"Hardcoded default. found in {panel_label}"
        assert "${db}.${table}_" in raw_sql, f"Missing ${{db}}.${{table}}_ in {panel_label}"
        assert "$__timeFilter(" in raw_sql, f"Missing $__timeFilter( in {panel_label}"

        suffixes = set(TABLE_REF_RE.findall(raw_sql))
        assert suffixes, f"No recognized table refs extracted in {panel_label}"
        unexpected = suffixes - RECOGNIZED_VIEW_SUFFIXES
        assert not unexpected, f"Unexpected view suffix(es) {unexpected} in {panel_label}"


@pytest.mark.parametrize(
    ("filename", "expected_vars"),
    [
        ("pytest-test-observer-overview.json", ("feature", "story")),
        ("pytest-test-observer-test-detail.json", ("feature", "story", "nodeid")),
        (
            "pytest-test-observer-failure-analysis.json",
            ("feature", "story", "branch", "error_type"),
        ),
    ],
)
def test_template_variable_queries_include_time_filter(
    filename: str, expected_vars: tuple[str, ...]
) -> None:
    dashboard = _load_dashboard(filename)
    for var_name in expected_vars:
        query = _var_by_name(dashboard, var_name)["query"]
        assert "$__timeFilter(" in query, f"{filename} var {var_name!r} missing $__timeFilter("
        assert "default." not in query, f"{filename} var {var_name!r} hardcodes default."


@pytest.mark.parametrize("panel_id", [8, 9, 10])
def test_overview_execution_span_panels_guard_zero_and_underflow(panel_id: int) -> None:
    dashboard = _load_dashboard("pytest-test-observer-overview.json")
    raw_sql = _panel_by_id(dashboard, panel_id)["targets"][0]["rawSql"]

    assert "minIf(started_at, started_at > 0) > 0" in raw_sql
    assert "max(finished_at) >= minIf(started_at, started_at > 0)" in raw_sql


def test_overview_panel_8_spans_subquery_includes_time_filter() -> None:
    dashboard = _load_dashboard("pytest-test-observer-overview.json")
    raw_sql = _panel_by_id(dashboard, 8)["targets"][0]["rawSql"]

    match = re.search(
        r"LEFT JOIN \((?P<subquery>.+?)\) AS spans USING \(run_id\)", raw_sql, re.DOTALL
    )
    assert match is not None, "Expected spans LEFT JOIN subquery in Overview panel 8"
    assert "$__timeFilter(" in match.group("subquery")


def test_test_detail_panel_11_events_sort_order() -> None:
    dashboard = _load_dashboard("pytest-test-observer-test-detail.json")
    raw_sql = _panel_by_id(dashboard, 11)["targets"][0]["rawSql"]
    assert "ORDER BY e.timestamp DESC, e.attempt DESC, e.seq DESC" in raw_sql


@pytest.mark.parametrize(("filename", "_expected_uid"), DASHBOARD_SPECS)
def test_timeseries_targets_project_time_and_scalar_stats_use_table_format(
    filename: str, _expected_uid: str
) -> None:
    dashboard = _load_dashboard(filename)
    for panel, target in _iter_panel_targets(dashboard):
        panel_label = f"{filename} panel {panel.get('id')} ({panel.get('title')})"
        raw_sql = target["rawSql"]
        if target.get("queryType") == "timeseries" or target.get("format") == 0:
            assert " AS time" in raw_sql, f"{panel_label} uses timeseries format without 'AS time'"
        if panel.get("type") == "stat":
            assert target.get("format") == 1, f"{panel_label} stat panel must use format=1"
            assert target.get("queryType") == "table"
            assert panel["options"]["reduceOptions"]["calcs"] == ["lastNotNull"]


def test_dashboards_expose_failure_diagnostics_and_xfail_xpass() -> None:
    overview = _load_dashboard("pytest-test-observer-overview.json")
    detail = _load_dashboard("pytest-test-observer-test-detail.json")

    reasons_sql = _panel_by_id(overview, 13)["targets"][0]["rawSql"]
    assert "error_type" in reasons_sql and "error_message" in reasons_sql
    assert "${db}.${table}_current" in reasons_sql

    status_pie_sql = _panel_by_id(overview, 3)["targets"][0]["rawSql"]
    assert "xfail" in status_pie_sql and "xpass" in status_pie_sql

    recent_attempts_sql = _panel_by_id(detail, 8)["targets"][0]["rawSql"]
    assert "error_type, error_message" in recent_attempts_sql


def test_overview_drilldown_links_preserve_filters_and_time_range() -> None:
    overview = _load_dashboard("pytest-test-observer-overview.json")
    drilldown_urls: list[tuple[int, str]] = []
    for panel in _iter_panels(overview.get("panels", [])):
        for override in panel.get("fieldConfig", {}).get("overrides", []):
            for prop in override.get("properties", []):
                if prop.get("id") != "links":
                    continue
                for link in prop.get("value", []):
                    url = link.get("url", "")
                    if "/d/pytest-test-observer-test-detail" in url:
                        drilldown_urls.append((panel["id"], url))

    assert {panel_id for panel_id, _ in drilldown_urls} == {5, 6, 12}
    for panel_id, url in drilldown_urls:
        assert "var-feature=${feature}" in url, f"Panel {panel_id} link missing var-feature"
        assert "var-story=${story}" in url, f"Panel {panel_id} link missing var-story"
        assert "${__url_time_range}" in url, f"Panel {panel_id} link missing ${{__url_time_range}}"


def test_overview_panel_8_uses_deterministic_min_timestamp() -> None:
    overview = _load_dashboard("pytest-test-observer-overview.json")
    raw_sql = _panel_by_id(overview, 8)["targets"][0]["rawSql"]
    assert "min(timestamp) AS time" in raw_sql
    assert "any(timestamp)" not in raw_sql


def test_overview_panel_8_spans_subquery_applies_feature_and_story_filters() -> None:
    overview = _load_dashboard("pytest-test-observer-overview.json")
    raw_sql = _panel_by_id(overview, 8)["targets"][0]["rawSql"]

    match = re.search(
        r"LEFT JOIN \((?P<subquery>.+?)\) AS spans USING \(run_id\)", raw_sql, re.DOTALL
    )
    assert match is not None, "Expected spans LEFT JOIN subquery in Overview panel 8"
    subquery = match.group("subquery")
    assert "has(allure_labels['feature'], unhex(${feature:singlequote}))" in subquery
    assert "has(allure_labels['story'], unhex(${story:singlequote}))" in subquery


def test_test_detail_panel_11_bounds_current_join() -> None:
    detail = _load_dashboard("pytest-test-observer-test-detail.json")
    raw_sql = _panel_by_id(detail, 11)["targets"][0]["rawSql"]

    match = re.search(r"LEFT JOIN \((?P<subquery>.+?)\) AS r ON ", raw_sql, re.DOTALL)
    assert match is not None, "Expected bounded LEFT JOIN subquery on _current in panel 11"
    subquery = match.group("subquery")
    assert "${db}.${table}_current" in subquery
    assert "nodeid = unhex(${nodeid:singlequote})" in subquery
    assert "$__timeFilter(timestamp)" in subquery


@pytest.mark.parametrize(("panel_id", "field_name"), [(8, "status"), (11, "test_status")])
def test_test_detail_status_mappings_include_unknown(panel_id: int, field_name: str) -> None:
    detail = _load_dashboard("pytest-test-observer-test-detail.json")
    panel = _panel_by_id(detail, panel_id)
    overrides = panel["fieldConfig"]["overrides"]
    matching = [o for o in overrides if o["matcher"] == {"id": "byName", "options": field_name}]
    assert len(matching) == 1, f"Expected single override for {field_name!r} in panel {panel_id}"
    mappings_prop = next(p for p in matching[0]["properties"] if p["id"] == "mappings")
    options = mappings_prop["value"][0]["options"]
    assert options["unknown"] == {"color": "purple", "index": 6}


def test_stat_quantile_panels_use_or_null_variants() -> None:
    overview = _load_dashboard("pytest-test-observer-overview.json")
    detail = _load_dashboard("pytest-test-observer-test-detail.json")

    panel_9_sql = _panel_by_id(overview, 9)["targets"][0]["rawSql"]
    panel_10_sql = _panel_by_id(overview, 10)["targets"][0]["rawSql"]
    detail_5_sql = _panel_by_id(detail, 5)["targets"][0]["rawSql"]

    assert "quantileExactOrNull(0.5)" in panel_9_sql
    assert "quantileExact(" not in panel_9_sql
    assert "quantileExactOrNull(0.9)" in panel_10_sql
    assert "quantileExact(" not in panel_10_sql
    assert "quantileExactOrNull(0.5)" in detail_5_sql
    assert "quantileExact(" not in detail_5_sql


def test_overview_panel_8_groups_by_run_id_with_anyif_metadata() -> None:
    overview = _load_dashboard("pytest-test-observer-overview.json")
    raw_sql = _panel_by_id(overview, 8)["targets"][0]["rawSql"]

    assert "GROUP BY run_id, ci_provider" not in raw_sql
    assert "GROUP BY run_id)" in raw_sql
    for col in ("ci_provider", "ci_run_id", "git_branch", "git_commit"):
        assert f"anyIf({col}, {col} != '') AS {col}" in raw_sql


def test_overview_panel_13_uses_argmax_for_sample_message() -> None:
    overview = _load_dashboard("pytest-test-observer-overview.json")
    raw_sql = _panel_by_id(overview, 13)["targets"][0]["rawSql"]

    assert (
        "argMaxIf(attempt_error_message, attempt_ts, attempt_error_message != '') AS sample_message"
        in raw_sql
    )
    assert "anyLast(" not in raw_sql


@pytest.mark.parametrize(("filename", "_expected_uid"), DASHBOARD_SPECS)
def test_no_clickhouse_aggregate_alias_shadowing(filename: str, _expected_uid: str) -> None:
    """Guard against ClickHouse code 184 (ILLEGAL_AGGREGATION) from aliasing aggregates to source column names."""
    dashboard = _load_dashboard(filename)
    forbidden = (
        "max(timestamp) AS timestamp",
        "AS status, argMaxIf(",
        "argMax(status, attempt) AS status, (countIf(status ",
    )
    for panel, target in _iter_panel_targets(dashboard):
        raw_sql = target["rawSql"]
        panel_label = f"{filename} panel {panel.get('id')} ({panel.get('title')})"
        for pattern in forbidden:
            assert pattern not in raw_sql, (
                f"{panel_label} contains shadowed alias pattern {pattern!r}"
            )


def test_overview_panel_13_links_to_failure_analysis() -> None:
    overview = _load_dashboard("pytest-test-observer-overview.json")
    panel = _panel_by_id(overview, 13)
    raw_sql = panel["targets"][0]["rawSql"]
    assert "hex(attempt_error_type) AS error_type_hex" in raw_sql

    overrides = panel["fieldConfig"]["overrides"]
    hex_override = next(
        o for o in overrides if o["matcher"] == {"id": "byName", "options": "error_type_hex"}
    )
    assert {"id": "custom.hidden", "value": True} in hex_override["properties"]

    err_override = next(
        o for o in overrides if o["matcher"] == {"id": "byName", "options": "error_type"}
    )
    links = next(p["value"] for p in err_override["properties"] if p["id"] == "links")
    assert len(links) == 1
    url = links[0]["url"]
    assert "/d/pytest-test-observer-failure-analysis" in url
    assert "var-feature=${feature}" in url
    assert "var-story=${story}" in url
    assert "var-error_type=${__data.fields.error_type_hex}" in url
    assert "${__url_time_range}" in url


def test_failure_analysis_panels_filter_by_branch_and_error_type() -> None:
    dashboard = _load_dashboard("pytest-test-observer-failure-analysis.json")
    for panel, target in _iter_panel_targets(dashboard):
        raw_sql = target["rawSql"]
        panel_label = f"failure-analysis panel {panel.get('id')} ({panel.get('title')})"
        assert "git_branch = unhex(${branch:singlequote})" in raw_sql, (
            f"{panel_label} missing branch filter"
        )
        assert "unhex(${error_type:singlequote})" in raw_sql, (
            f"{panel_label} missing error_type filter"
        )


def test_failure_analysis_drilldown_links_preserve_filters_and_time_range() -> None:
    dashboard = _load_dashboard("pytest-test-observer-failure-analysis.json")
    test_detail_urls: list[tuple[int, str]] = []
    self_filter_urls: list[tuple[int, str]] = []

    for panel in _iter_panels(dashboard.get("panels", [])):
        for override in panel.get("fieldConfig", {}).get("overrides", []):
            for prop in override.get("properties", []):
                if prop.get("id") != "links":
                    continue
                for link in prop.get("value", []):
                    url = link.get("url", "")
                    if "/d/pytest-test-observer-test-detail" in url:
                        test_detail_urls.append((panel["id"], url))
                    elif "/d/pytest-test-observer-failure-analysis" in url:
                        self_filter_urls.append((panel["id"], url))

    assert {panel_id for panel_id, _ in test_detail_urls} == {9, 10}
    for panel_id, url in test_detail_urls:
        assert "var-feature=${feature}" in url, f"Panel {panel_id} link missing var-feature"
        assert "var-story=${story}" in url, f"Panel {panel_id} link missing var-story"
        assert "var-nodeid=${__data.fields.nodeid_hex}" in url, (
            f"Panel {panel_id} link missing var-nodeid"
        )
        assert "${__url_time_range}" in url, f"Panel {panel_id} link missing time range"

    assert {panel_id for panel_id, _ in self_filter_urls} == {8}
    for panel_id, url in self_filter_urls:
        assert "var-branch=${branch}" in url, f"Panel {panel_id} link missing var-branch"
        assert "var-error_type=${__data.fields.error_type_hex}" in url, (
            f"Panel {panel_id} link missing var-error_type"
        )
        assert "${__url_time_range}" in url, f"Panel {panel_id} link missing time range"
