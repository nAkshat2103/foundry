from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from foundry_orchestrator.github_issues import GitHubIssue
from foundry_orchestrator.llm import LLMRequest


class IssueSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    acceptance_criteria: list[str]
    open_questions: list[str]


def build_issue_spec_request(run_id: str, issue: GitHubIssue) -> LLMRequest:
    return LLMRequest(
        run_id=run_id,
        step_key="issue_spec_generated",
        system_prompt=(
            "Draft a concise implementation spec using only the supplied GitHub "
            "issue. Keep acceptance criteria testable. Put ambiguities and missing "
            "requirements in open_questions. Do not invent facts."
        ),
        user_prompt=(
            f"Issue title: {issue.title}\n\nIssue body:\n{issue.body or '(empty)'}"
        ),
        response_schema=IssueSpec.model_json_schema(),
        response_schema_name="issue_spec",
        max_completion_tokens=400,
    )
