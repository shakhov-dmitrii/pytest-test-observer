from __future__ import annotations

import enum
from typing import Any

import pytest

from pytest_test_observer import allure_compat


class _Mark:
    def __init__(self, name: str, args: tuple[Any, ...] = (), kwargs: dict[str, Any] | None = None):
        self.name = name
        self.args = args
        self.kwargs = kwargs or {}


class _FakeItem:
    def __init__(self, marks: list[_Mark], function: Any = None, obj: Any = None) -> None:
        self._marks = marks
        self.function = function
        self.obj = obj

    def iter_markers(self, name: str | None = None) -> Any:
        for mark in self._marks:
            if name is None or mark.name == name:
                yield mark


def test_extract_allure_meta_walks_markers_once_and_ignores_incomplete_marks() -> None:
    calls = 0

    class _CountingItem(_FakeItem):
        def iter_markers(self, name: str | None = None) -> Any:
            nonlocal calls
            calls += 1
            return super().iter_markers(name)

    class LabelType(str, enum.Enum):
        FEATURE = "feature"
        SEVERITY = "severity"

    class Severity(str, enum.Enum):
        CRITICAL = "critical"

    def fn() -> None:
        pass

    setattr(fn, "__allure_display_name__", "Fast path")  # noqa: B010
    marks = [
        _Mark("smoke"),
        _Mark("allure_display_name"),
        _Mark("allure_label", ("orphan",), {}),  # missing label_type ignored
        _Mark("allure_link", (), {"link_type": "issue"}),  # missing url arg ignored
        _Mark("allure_label", ("Auth", "Storage", "Auth"), {"label_type": LabelType.FEATURE}),
        _Mark("allure_label", (Severity.CRITICAL,), {"label_type": LabelType.SEVERITY}),
        _Mark("allure_label", ("TC-101",), {"label_type": "as_id"}),
        _Mark("allure_link", ("https://issues/9",), {"link_type": "issue", "name": "9"}),
    ]
    item = _CountingItem([*marks, *marks], function=fn)
    meta = allure_compat.extract_allure_meta(item)  # type: ignore[arg-type]
    assert calls == 1
    assert meta == {
        "labels": {
            "feature": ["Auth", "Storage"],
            "severity": ["critical"],
            "as_id": ["TC-101"],
        },
        "links": [("issue", "https://issues/9", "9")],
        "title": "Fast path",
        "severity": "critical",
        "allure_id": "TC-101",
    }


def test_repeated_links_deduplicate_exact_identity_without_collapsing_distinct_links() -> None:
    marks = [
        _Mark("allure_link", ("https://issues/1",), {"link_type": "issue", "name": "Bug"}),
        _Mark("allure_link", ("https://issues/1",), {"link_type": "link", "name": "Bug"}),
        _Mark("allure_link", ("https://issues/1",), {"link_type": "issue", "name": "Details"}),
        _Mark("allure_link", ("https://issues/2",), {"link_type": "issue", "name": "Bug"}),
    ]
    meta = allure_compat.extract_allure_meta(_FakeItem([*marks, *reversed(marks)]))  # type: ignore[arg-type]
    assert meta["links"] == [
        ("issue", "https://issues/1", "Bug"),
        ("link", "https://issues/1", "Bug"),
        ("issue", "https://issues/1", "Details"),
        ("issue", "https://issues/2", "Bug"),
    ]


def test_extract_title_falls_back_to_item_obj_and_empty_when_absent() -> None:
    def obj_fn() -> None:
        pass

    setattr(obj_fn, "__allure_display_name__", "Obj title")  # noqa: B010
    with_obj = allure_compat.extract_allure_meta(_FakeItem([], function=None, obj=obj_fn))  # type: ignore[arg-type]
    assert with_obj["title"] == "Obj title"

    empty = allure_compat.extract_allure_meta(_FakeItem([]))  # type: ignore[arg-type]
    assert empty == allure_compat.empty_allure_meta()


def test_real_async_class_and_method_allure_decorators_deduplicate(
    pytester: pytest.Pytester, fake_clients: list[Any], isolate_buffer_and_run_id: Any
) -> None:
    pytest.importorskip("pytest_asyncio")
    pytester.makepyfile(
        """
        import asyncio
        import allure
        import pytest

        @allure.feature("Shared")
        @allure.tag("shared", "class")
        @allure.link("https://example.com/reference", name="Reference", link_type="docs")
        class TestAsync:
            @pytest.mark.asyncio
            @allure.feature("Async")
            @allure.feature("Async")
            @allure.tag("shared", "method")
            @allure.link("https://example.com/reference", name="Reference", link_type="docs")
            @allure.link("https://example.com/reference", name="Alternate", link_type="docs")
            @allure.title("Async metadata")
            async def test_metadata(self):
                await asyncio.sleep(0)
        """
    )
    result = pytester.runpytest_inprocess("--ch-url=localhost:8123", "--ch-table=async_meta")
    result.assert_outcomes(passed=1)
    _, raw_rows, cols = fake_clients[0].inserts[0]
    rows = [dict(zip(cols, r, strict=True)) for r in raw_rows]
    assert len(rows) == 3
    for row in rows:
        assert row["markers"] == ["asyncio"]
        assert row["allure_labels"]["feature"] == ["Async", "Shared"]
        assert row["allure_labels"]["tag"] == ["shared", "method", "class"]
        assert row["allure_title"] == "Async metadata"
        assert len(row["allure_links"]) == 2
        assert {tuple(link) for link in row["allure_links"]} == {
            ("docs", "https://example.com/reference", "Reference"),
            ("docs", "https://example.com/reference", "Alternate"),
        }
