from __future__ import annotations

from typing import Any

import pytest

from pytest_test_observer import context
from pytest_test_observer.constants import _CI_PROVIDERS


@pytest.fixture(autouse=True)
def _clear_ci_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for provider in _CI_PROVIDERS:
        for var in (
            provider.sentinel,
            *provider.run_id_vars,
            *provider.commit_vars,
            *provider.branch_vars,
        ):
            monkeypatch.delenv(var, raising=False)


class _Completed:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout
        self.returncode = 0


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (
            {
                "GITHUB_ACTIONS": "true",
                "GITHUB_RUN_ID": "12345",
                "GITHUB_SHA": "deadbeef",
                "GITHUB_REF_NAME": "main",
            },
            {
                "ci_provider": "github",
                "ci_run_id": "12345",
                "git_commit": "deadbeef",
                "git_branch": "main",
            },
        ),
        (
            {
                "GITHUB_ACTIONS": "true",
                "GITHUB_HEAD_REF": "feature/x",
                "GITHUB_REF_NAME": "1234/merge",
            },
            {
                "ci_provider": "github",
                "ci_run_id": "",
                "git_commit": "",
                "git_branch": "feature/x",
            },
        ),
        (
            {
                "GITLAB_CI": "true",
                "CI_PIPELINE_ID": "999",
                "CI_COMMIT_SHA": "abc123",
                "CI_COMMIT_REF_NAME": "develop",
            },
            {
                "ci_provider": "gitlab",
                "ci_run_id": "999",
                "git_commit": "abc123",
                "git_branch": "develop",
            },
        ),
        (
            {
                "CIRCLECI": "true",
                "CIRCLE_BUILD_NUM": "77",
                "CIRCLE_SHA1": "f00d",
                "CIRCLE_BRANCH": "release",
            },
            {
                "ci_provider": "circle",
                "ci_run_id": "77",
                "git_commit": "f00d",
                "git_branch": "release",
            },
        ),
        (
            {
                "JENKINS_URL": "http://jenkins/",
                "BUILD_ID": "42",
                "GIT_COMMIT": "cafe",
                "GIT_BRANCH": "origin/main",
            },
            {
                "ci_provider": "jenkins",
                "ci_run_id": "42",
                "git_commit": "cafe",
                "git_branch": "origin/main",
            },
        ),
        (
            {
                "JENKINS_URL": "http://jenkins/",
                "BUILD_NUMBER": "7",
            },
            {
                "ci_provider": "jenkins",
                "ci_run_id": "7",
                "git_commit": "",
                "git_branch": "",
            },
        ),
    ],
)
def test_detect_ci_context_providers(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: dict[str, str]
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert context.is_ci() is True
    assert context.detect_ci_context() == expected


def test_is_ci_false_when_no_sentinels() -> None:
    assert context.is_ci() is False


def test_local_fallback_queries_git_commit_and_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: Any) -> _Completed:
        captured.append(args)
        if args == ["git", "rev-parse", "HEAD"]:
            return _Completed("commit-sha\n")
        if args == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return _Completed("local-branch\n")
        raise AssertionError(f"unexpected git command: {args}")

    monkeypatch.setattr(context.subprocess, "run", fake_run)
    assert context.detect_ci_context() == {
        "ci_provider": "local",
        "ci_run_id": "",
        "git_commit": "commit-sha",
        "git_branch": "local-branch",
    }
    assert captured == [
        ["git", "rev-parse", "HEAD"],
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
    ]


def test_local_git_failure_returns_empty(git_not_installed: None) -> None:
    assert context.detect_ci_context() == {
        "ci_provider": "local",
        "ci_run_id": "",
        "git_commit": "",
        "git_branch": "",
    }
