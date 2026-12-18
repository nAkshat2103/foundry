from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from temporalio.client import Client
from temporalio.worker import Worker

from foundry_orchestrator.activities import (
    record_run_started,
)
from foundry_orchestrator.database import get_session_factory
from foundry_orchestrator.git_workspaces import GitWorkspace
from foundry_orchestrator.github_issues import GitHubIssue, GitHubIssueRef
from foundry_orchestrator.inventory import (
    RepositoryFile,
    RepositoryInventory,
    planner_file_candidates,
)
from foundry_orchestrator.llm import (
    LLMResult,
    recording_path,
)
from foundry_orchestrator.models import AgentStepRecord, RunRecord
from foundry_orchestrator.plans import (
    PlanTask,
    TaskPlan,
    build_task_plan_request,
)
from foundry_orchestrator.specs import IssueSpec, build_issue_spec_request
from foundry_orchestrator.worker import WORKER_ACTIVITIES
from foundry_orchestrator.workflow import FoundryRunWorkflow


async def execute_workflow(
    issue_url: str, task_queue: str, run_id: str
) -> dict[str, object]:
    client = await Client.connect(
        os.environ.get("FOUNDRY_TEMPORAL_ADDRESS", "localhost:7233"),
        namespace=os.environ.get("FOUNDRY_TEMPORAL_NAMESPACE", "foundry"),
    )
    with ThreadPoolExecutor(max_workers=1) as activity_executor:
        async with Worker(
            client,
            task_queue=task_queue,
            activity_executor=activity_executor,
            activities=list(WORKER_ACTIVITIES),
            workflows=[FoundryRunWorkflow],
        ):
            result = await client.execute_workflow(
                "FoundryRunWorkflow",
                issue_url,
                id=run_id,
                task_queue=task_queue,
            )
    return cast(dict[str, object], result)


def test_worker_executes_workflow_through_temporal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    issue_url = "https://github.com/example/project/issues/7"
    task_queue = f"foundry-test-{uuid4().hex}"
    run_id = f"test-{uuid4()}"
    fetched_issue = GitHubIssue(
        owner="example",
        repo="project",
        number=7,
        title="Sample issue",
        body="Details for the sample issue.",
        state="open",
        html_url=issue_url,
    )
    spec = IssueSpec(
        summary="Add a sample feature.",
        acceptance_criteria=["The feature works."],
        open_questions=[],
    )
    inventory = RepositoryInventory(
        file_count=3,
        files=[
            RepositoryFile(path="README.md", language="markdown"),
            RepositoryFile(path="src/main.py", language="python"),
            RepositoryFile(path="tests/test_main.py", language="python"),
        ],
        language_counts={"markdown": 1, "python": 2},
        truncated=False,
    )
    request = build_issue_spec_request(run_id, fetched_issue)
    path = recording_path(request, tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        LLMResult(
            text=spec.model_dump_json(),
            model="openai/gpt-oss-20b",
            tokens_in=23,
            tokens_out=7,
            cost_usd=Decimal("0.00000641"),
            latency_ms=12,
        ).model_dump_json(),
        encoding="utf-8",
    )
    plan = TaskPlan(
        tasks=[
            PlanTask(
                task_id="define-contract",
                title="Define the contract",
                description="Agree on the public interface.",
                depends_on=[],
                target_files=["src/main.py"],
                target_symbols=[],
            ),
            PlanTask(
                task_id="implement",
                title="Implement the behavior",
                description="Build the requested feature.",
                depends_on=["define-contract"],
                target_files=["src/main.py", "tests/test_main.py"],
                target_symbols=[],
            ),
        ]
    )
    candidate_paths = planner_file_candidates(inventory)
    plan_request = build_task_plan_request(run_id, spec, candidate_paths, [])
    plan_path = recording_path(plan_request, tmp_path)
    plan_path.write_text(
        LLMResult(
            text=plan.model_dump_json(),
            model="openai/gpt-oss-20b",
            tokens_in=32,
            tokens_out=24,
            cost_usd=Decimal("0.00001408"),
            latency_ms=18,
        ).model_dump_json(),
        encoding="utf-8",
    )
    monkeypatch.setenv("FOUNDRY_LLM_MODE", "replay")
    monkeypatch.setenv("FOUNDRY_LLM_RECORDINGS_DIR", str(tmp_path))

    class FakeGitHubIssueClient:
        def get_issue(self, issue_ref: GitHubIssueRef) -> GitHubIssue:
            return GitHubIssue(
                owner=issue_ref.owner,
                repo=issue_ref.repo,
                number=issue_ref.number,
                title="Sample issue",
                body="Details for the sample issue.",
                state="open",
                html_url=issue_url,
            )

    monkeypatch.setattr(
        "foundry_orchestrator.activities.GitHubIssueClient",
        FakeGitHubIssueClient,
    )

    class FakeGitWorktreeManager:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def prepare(self, requested_run_id: str, repository_url: str) -> GitWorkspace:
            assert requested_run_id == run_id
            assert repository_url == "https://github.com/example/project.git"
            workspace_path = tmp_path / "workspaces" / run_id
            workspace_path.mkdir(parents=True)
            return GitWorkspace(
                workspace_path=workspace_path,
                relative_path=f"workspaces/{run_id}",
                branch=f"foundry/{run_id}",
                commit="abc123",
            )

    monkeypatch.setenv("FOUNDRY_SANDBOX_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "foundry_orchestrator.activities.GitWorktreeManager",
        FakeGitWorktreeManager,
    )
    monkeypatch.setattr(
        "foundry_orchestrator.activities.build_repository_inventory",
        lambda workspace: inventory,
    )
    result = asyncio.run(execute_workflow(issue_url, task_queue, run_id))

    try:
        assert result == {
            "spec": spec.model_dump(mode="json"),
            "plan": plan.model_dump(mode="json"),
            "workspace": {
                "repository": "example/project",
                "workspace": f"workspaces/{run_id}",
                "branch": f"foundry/{run_id}",
                "commit": "abc123",
            },
            "inventory": inventory.model_dump(mode="json"),
            "python_map": {
                "python_file_count": 2,
                "scanned_file_count": 0,
                "files": [],
                "truncated": False,
            },
        }
        with get_session_factory()() as session:
            run = session.get(RunRecord, run_id)
            steps = session.scalars(
                select(AgentStepRecord).where(AgentStepRecord.run_id == run_id)
            ).all()
            assert run is not None
            assert run.issue_url == issue_url
            assert {step.step_key for step in steps} == {
                "run_started",
                "github_issue_fetched",
                "issue_spec_generated",
                "task_plan_generated",
                "github_workspace_prepared",
                "repository_inventory_created",
                "python_repository_mapped",
            }
            issue_step = next(
                step for step in steps if step.step_key == "github_issue_fetched"
            )
            assert issue_step.output_data == {
                "owner": "example",
                "repo": "project",
                "number": 7,
                "title": "Sample issue",
                "body": "Details for the sample issue.",
                "state": "open",
                "html_url": issue_url,
            }
            spec_step = next(
                step for step in steps if step.step_key == "issue_spec_generated"
            )
            assert spec_step.output_data == spec.model_dump(mode="json")
            assert spec_step.tokens_in == 23
            assert spec_step.tokens_out == 7
            assert spec_step.cost_usd == Decimal("0.000006")
            plan_step = next(
                step for step in steps if step.step_key == "task_plan_generated"
            )
            assert plan_step.output_data == plan.model_dump(mode="json")
            assert plan_step.tokens_in == 32
            assert plan_step.tokens_out == 24
            workspace_step = next(
                step for step in steps if step.step_key == "github_workspace_prepared"
            )
            assert workspace_step.output_data == result["workspace"]
            inventory_step = next(
                step
                for step in steps
                if step.step_key == "repository_inventory_created"
            )
            assert inventory_step.output_data == result["inventory"]
            python_map_step = next(
                step for step in steps if step.step_key == "python_repository_mapped"
            )
            assert python_map_step.output_data == result["python_map"]
    finally:
        with get_session_factory().begin() as session:
            session.execute(delete(RunRecord).where(RunRecord.id == run_id))


def test_run_start_activity_is_idempotent() -> None:
    run_id = f"test-{uuid4()}"
    issue_url = "https://github.com/example/project/issues/8"

    try:
        record_run_started(run_id, issue_url)
        record_run_started(run_id, issue_url)

        with get_session_factory()() as session:
            run_count = session.scalar(
                select(func.count())
                .select_from(RunRecord)
                .where(RunRecord.id == run_id)
            )
            step_count = session.scalar(
                select(func.count())
                .select_from(AgentStepRecord)
                .where(AgentStepRecord.run_id == run_id)
            )
        assert run_count == 1
        assert step_count == 1
    finally:
        with get_session_factory().begin() as session:
            session.execute(delete(RunRecord).where(RunRecord.id == run_id))
