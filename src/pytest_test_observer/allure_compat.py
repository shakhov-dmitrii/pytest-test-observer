"""Allure metadata extraction without importing allure-pytest."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pytest_test_observer.constants import (
    DISPLAY_NAME_ATTR,
    ID_LABEL,
    LABEL_MARK,
    LABEL_TYPE_KEY,
    LINK_MARK,
    LINK_NAME_KEY,
    LINK_TYPE_KEY,
    SEVERITY_LABEL,
)
from pytest_test_observer.helper import as_str
from pytest_test_observer.models import AllureMeta

if TYPE_CHECKING:
    import pytest

__all__ = (
    "AllureMeta",
    "empty_allure_meta",
    "extract_allure_meta",
)


def extract_allure_meta(item: pytest.Item) -> AllureMeta:
    """Extract Allure labels, links, title, severity, and ID from an item."""
    meta = empty_allure_meta()

    for mark in item.iter_markers():
        if mark.name == LABEL_MARK:
            label_type = mark.kwargs.get(LABEL_TYPE_KEY)
            if label_type is None:
                continue
            values = meta["labels"].setdefault(as_str(label_type), [])
            for value in mark.args:
                value_str = as_str(value)
                if value_str not in values:
                    values.append(value_str)
        elif mark.name == LINK_MARK:
            if not mark.args:
                continue
            link = (
                as_str(mark.kwargs.get(LINK_TYPE_KEY, "")),
                as_str(mark.args[0]),
                as_str(mark.kwargs.get(LINK_NAME_KEY, "")),
            )
            if link not in meta["links"]:
                meta["links"].append(link)

    func = getattr(item, "function", None) or getattr(item, "obj", None)
    if func is not None:
        meta["title"] = str(getattr(func, DISPLAY_NAME_ATTR, "") or "")
    meta["severity"] = next(iter(meta["labels"].get(SEVERITY_LABEL, ())), "")
    meta["allure_id"] = next(iter(meta["labels"].get(ID_LABEL, ())), "")
    return meta


def empty_allure_meta() -> AllureMeta:
    return {
        "labels": {},
        "links": [],
        "title": "",
        "severity": "",
        "allure_id": "",
    }
