from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict

GITHUB_API_BASE_URL = "https://api.github.com"
GITHUB_API_VERSION = "2026-03-10"


class GitHubIssueRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str
    repo: str
    number: int


class GitHubIssue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    owner: str
    repo: str
    number: int
    title: str
    body: str | None
    state: str
    html_url: str


class GitHubPullRequestNotSupportedError(ValueError):
    pass


def parse_github_issue_url(issue_url: str) -> GitHubIssueRef:
    parsed = urlsplit(issue_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
    ):
        raise ValueError("issue URL must use the https://github.com host")

    path_parts = [unquote(part) for part in parsed.path.strip("/").split("/")]
    if len(path_parts) != 4 or path_parts[2] != "issues":
        raise ValueError("issue URL must have the form /owner/repo/issues/number")

    owner, repo, _, number_text = path_parts
    if not re.fullmatch(r"[A-Za-z0-9-]+", owner):
        raise ValueError("issue URL contains an invalid repository owner")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", repo):
        raise ValueError("issue URL contains an invalid repository name")
    if not number_text.isdecimal() or int(number_text) < 1:
        raise ValueError("issue number must be a positive integer")

    return GitHubIssueRef(owner=owner, repo=repo, number=int(number_text))


class GitHubIssueClient:
    def __init__(
        self,
        token: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._token = token
        self._transport = transport

    def get_issue(self, issue_ref: GitHubIssueRef) -> GitHubIssue:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "Foundry",
        }
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"

        with httpx.Client(
            base_url=GITHUB_API_BASE_URL,
            headers=headers,
            timeout=10.0,
            transport=self._transport,
        ) as client:
            response = client.get(
                f"/repos/{issue_ref.owner}/{issue_ref.repo}/issues/{issue_ref.number}"
            )
        response.raise_for_status()
        payload = response.json()
        if "pull_request" in payload:
            raise GitHubPullRequestNotSupportedError(
                "Pull request URLs are not supported; provide an issue URL"
            )
        return GitHubIssue(
            owner=issue_ref.owner,
            repo=issue_ref.repo,
            number=payload["number"],
            title=payload["title"],
            body=payload.get("body"),
            state=payload["state"],
            html_url=payload["html_url"],
        )
