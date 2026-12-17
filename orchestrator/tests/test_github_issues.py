from __future__ import annotations

import httpx
import pytest

from foundry_orchestrator.github_issues import (
    GitHubIssueClient,
    GitHubIssueRef,
    GitHubPullRequestNotSupportedError,
    parse_github_issue_url,
)


def test_parse_github_issue_url() -> None:
    issue_ref = parse_github_issue_url("https://github.com/example/project/issues/42")

    assert issue_ref == GitHubIssueRef(owner="example", repo="project", number=42)


@pytest.mark.parametrize(
    "issue_url",
    [
        "http://github.com/example/project/issues/42",
        "https://evil.example/example/project/issues/42",
        "https://github.com/example/project/pull/42",
        "https://github.com/example/project/issues/nope",
        "https://github.com/example/%2Fprivate/issues/42",
    ],
)
def test_parse_rejects_non_issue_urls(issue_url: str) -> None:
    with pytest.raises(ValueError):
        parse_github_issue_url(issue_url)


def test_public_issue_request_has_no_auth_header() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/example/project/issues/42"
        assert request.headers["Accept"] == "application/vnd.github+json"
        assert request.headers["X-GitHub-Api-Version"] == "2026-03-10"
        assert "Authorization" not in request.headers
        return httpx.Response(
            200,
            json={
                "number": 42,
                "title": "Example issue",
                "body": "Issue details",
                "state": "open",
                "html_url": "https://github.com/example/project/issues/42",
            },
        )

    client = GitHubIssueClient(transport=httpx.MockTransport(respond))
    issue = client.get_issue(GitHubIssueRef(owner="example", repo="project", number=42))

    assert issue.title == "Example issue"
    assert issue.body == "Issue details"
    assert issue.owner == "example"
    assert issue.repo == "project"


def test_optional_token_is_added_by_client() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer later-token"
        return httpx.Response(
            200,
            json={
                "number": 42,
                "title": "Example issue",
                "body": None,
                "state": "open",
                "html_url": "https://github.com/example/project/issues/42",
            },
        )

    client = GitHubIssueClient(
        token="later-token", transport=httpx.MockTransport(respond)
    )
    issue = client.get_issue(GitHubIssueRef(owner="example", repo="project", number=42))

    assert issue.body is None


def test_http_errors_are_propagated() -> None:
    client = GitHubIssueClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(404, request=request)
        )
    )

    with pytest.raises(httpx.HTTPStatusError):
        client.get_issue(GitHubIssueRef(owner="example", repo="project", number=42))


def test_pull_requests_returned_by_issue_endpoint_are_rejected() -> None:
    client = GitHubIssueClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"number": 42, "pull_request": {"url": "https://api.github.com"}},
            )
        )
    )

    with pytest.raises(GitHubPullRequestNotSupportedError):
        client.get_issue(GitHubIssueRef(owner="example", repo="project", number=42))
