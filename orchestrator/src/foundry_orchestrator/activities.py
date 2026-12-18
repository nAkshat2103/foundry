from __future__ import annotations

import os
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from temporalio import activity
from temporalio.exceptions import ApplicationError

from foundry_orchestrator.database import get_session_factory
from foundry_orchestrator.git_workspaces import GitWorktreeManager
from foundry_orchestrator.github_issues import (
    GitHubIssue,
    GitHubIssueClient,
    GitHubPullRequestNotSupportedError,
    parse_github_issue_url,
)
from foundry_orchestrator.inventory import (
    RepositoryInventory,
    build_repository_inventory,
    planner_file_candidates,
)
from foundry_orchestrator.llm import LLMWrapper
from foundry_orchestrator.models import AgentStepRecord, RunRecord
from foundry_orchestrator.plans import (
    TaskPlan,
    build_task_plan_request,
    validate_task_plan_paths,
    validate_task_plan_symbols,
)
from foundry_orchestrator.python_map import (
    PythonRepositoryMap,
    build_python_repository_map,
    planner_symbol_candidates,
)
from foundry_orchestrator.sandbox import SandboxExecutor, SandboxTaskRequest
from foundry_orchestrator.specs import IssueSpec, build_issue_spec_request


@activity.defn(name="record_run_started")
def record_run_started(run_id: str, issue_url: str) -> None:
    session_factory = get_session_factory()
    with session_factory.begin() as session:
        session.execute(
            insert(RunRecord)
            .values(id=run_id, issue_url=issue_url)
            .on_conflict_do_nothing(index_elements=[RunRecord.id])
        )
        session.execute(
            insert(AgentStepRecord)
            .values(
                run_id=run_id,
                agent="system",
                step_key="run_started",
                input_data={"issue_url": issue_url},
                output_data=None,
                tool_calls=[],
                tokens_in=0,
                tokens_out=0,
                cost_usd=Decimal("0"),
                latency_ms=None,
            )
            .on_conflict_do_nothing(constraint="uq_agent_steps_run_step")
        )


@activity.defn(name="fetch_github_issue")
def fetch_github_issue(run_id: str, issue_url: str) -> dict[str, Any]:
    step_key = "github_issue_fetched"
    session_factory = get_session_factory()
    with session_factory() as session:
        existing_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == step_key,
            )
        )
        if existing_step is not None and existing_step.output_data is not None:
            return existing_step.output_data

    try:
        issue_ref = parse_github_issue_url(issue_url)
    except ValueError as exc:
        raise ApplicationError(
            str(exc), type="InvalidGitHubIssueUrl", non_retryable=True
        ) from exc

    try:
        issue = GitHubIssueClient().get_issue(issue_ref)
    except GitHubPullRequestNotSupportedError as exc:
        raise ApplicationError(
            str(exc), type="GitHubPullRequestNotSupported", non_retryable=True
        ) from exc
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        if status_code < 500 and status_code != 429:
            raise ApplicationError(
                f"GitHub returned HTTP {status_code} for the issue URL",
                type="GitHubIssueRequestRejected",
                non_retryable=True,
            ) from exc
        raise
    except ValidationError as exc:
        raise ApplicationError(
            "GitHub returned an invalid issue response",
            type="InvalidGitHubIssueResponse",
            non_retryable=True,
        ) from exc

    output_data = issue.model_dump(mode="json")
    with session_factory.begin() as session:
        session.execute(
            insert(AgentStepRecord)
            .values(
                run_id=run_id,
                agent="system",
                step_key=step_key,
                input_data={"issue_url": issue_url},
                output_data=output_data,
                tool_calls=[],
                tokens_in=0,
                tokens_out=0,
                cost_usd=Decimal("0"),
                latency_ms=None,
            )
            .on_conflict_do_nothing(constraint="uq_agent_steps_run_step")
        )
    return output_data


@activity.defn(name="generate_issue_spec")
def generate_issue_spec(run_id: str) -> dict[str, Any]:
    step_key = "issue_spec_generated"
    session_factory = get_session_factory()
    with session_factory() as session:
        existing_spec = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == step_key,
            )
        )
        if existing_spec is not None and existing_spec.output_data is not None:
            return existing_spec.output_data

        issue_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == "github_issue_fetched",
            )
        )
        if issue_step is None or issue_step.output_data is None:
            raise ApplicationError(
                "Issue details must be fetched before spec generation",
                type="GitHubIssueMissing",
                non_retryable=True,
            )

        try:
            issue = GitHubIssue.model_validate(issue_step.output_data)
        except ValidationError as exc:
            raise ApplicationError(
                "Stored GitHub issue data is invalid",
                type="InvalidStoredGitHubIssue",
                non_retryable=True,
            ) from exc

    request = build_issue_spec_request(run_id, issue)
    result = LLMWrapper().complete(request)
    try:
        spec = IssueSpec.model_validate_json(result.text)
    except ValidationError as exc:
        raise ApplicationError(
            "The model response did not match the issue spec schema",
            type="InvalidIssueSpecResponse",
            non_retryable=True,
        ) from exc

    output_data = spec.model_dump(mode="json")
    with session_factory.begin() as session:
        session.execute(
            insert(AgentStepRecord)
            .values(
                run_id=run_id,
                agent="spec",
                step_key=step_key,
                input_data={
                    "issue_title": issue.title,
                    "issue_body": issue.body,
                },
                output_data=output_data,
                tool_calls=[],
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cost_usd=result.cost_usd,
                latency_ms=result.latency_ms,
            )
            .on_conflict_do_nothing(constraint="uq_agent_steps_run_step")
        )
    return output_data


@activity.defn(name="generate_task_plan")
def generate_task_plan(run_id: str, use_symbol_context: bool = False) -> dict[str, Any]:
    step_key = "task_plan_generated"
    session_factory = get_session_factory()
    with session_factory() as session:
        existing_plan = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == step_key,
            )
        )
        if existing_plan is not None and existing_plan.output_data is not None:
            return existing_plan.output_data

        spec_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == "issue_spec_generated",
            )
        )
        if spec_step is None or spec_step.output_data is None:
            raise ApplicationError(
                "An issue spec must exist before task planning",
                type="IssueSpecMissing",
                non_retryable=True,
            )
        inventory_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == "repository_inventory_created",
            )
        )
        python_map_step = (
            session.scalar(
                select(AgentStepRecord).where(
                    AgentStepRecord.run_id == run_id,
                    AgentStepRecord.step_key == "python_repository_mapped",
                )
            )
            if use_symbol_context
            else None
        )
        try:
            spec = IssueSpec.model_validate(spec_step.output_data)
            inventory = (
                RepositoryInventory.model_validate(inventory_step.output_data)
                if inventory_step is not None and inventory_step.output_data is not None
                else None
            )
            repository_map = (
                PythonRepositoryMap.model_validate(python_map_step.output_data)
                if python_map_step is not None
                and python_map_step.output_data is not None
                else None
            )
        except ValidationError as exc:
            raise ApplicationError(
                "Stored issue spec or repository inventory is invalid",
                type="InvalidStoredPlanningContext",
                non_retryable=True,
            ) from exc

    candidate_paths = planner_file_candidates(inventory) if inventory else []
    if use_symbol_context and repository_map is None:
        raise ApplicationError(
            "Python map missing", type="PythonRepositoryMapMissing", non_retryable=True
        )
    candidate_symbols = (
        planner_symbol_candidates(repository_map, candidate_paths)
        if repository_map
        else []
    )
    request = build_task_plan_request(run_id, spec, candidate_paths, candidate_symbols)
    result = LLMWrapper().complete(request)
    try:
        plan = TaskPlan.model_validate_json(result.text)
    except ValidationError as exc:
        raise ApplicationError(
            "The model response did not match the task plan schema",
            type="InvalidTaskPlanResponse",
            non_retryable=True,
        ) from exc

    try:
        validate_task_plan_paths(plan, candidate_paths)
        validate_task_plan_symbols(plan, candidate_symbols)
    except ValueError as exc:
        raise ApplicationError(
            "The task plan referenced paths or symbols outside supplied candidates",
            type="InvalidTaskPlanPaths",
            non_retryable=True,
        ) from exc

    output_data = plan.model_dump(mode="json")
    with session_factory.begin() as session:
        session.execute(
            insert(AgentStepRecord)
            .values(
                run_id=run_id,
                agent="planner",
                step_key=step_key,
                input_data={
                    "spec": spec.model_dump(mode="json"),
                    "candidate_paths": candidate_paths,
                    "candidate_symbols": [
                        item.model_dump(mode="json") for item in candidate_symbols
                    ],
                },
                output_data=output_data,
                tool_calls=[],
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cost_usd=result.cost_usd,
                latency_ms=result.latency_ms,
            )
            .on_conflict_do_nothing(constraint="uq_agent_steps_run_step")
        )
    return output_data


@activity.defn(name="execute_sandbox_task")
def execute_sandbox_task(request_data: dict[str, Any]) -> dict[str, Any]:
    try:
        request = SandboxTaskRequest.model_validate(request_data)
    except ValidationError as exc:
        raise ApplicationError(
            "Sandbox task request is invalid",
            type="InvalidSandboxTaskRequest",
            non_retryable=True,
        ) from exc

    step_key = f"sandbox_task_{request.task_id}"
    session_factory = get_session_factory()
    with session_factory() as session:
        existing_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == request.run_id,
                AgentStepRecord.step_key == step_key,
            )
        )
        if existing_step is not None and existing_step.output_data is not None:
            return existing_step.output_data

    root_setting = os.environ.get("FOUNDRY_SANDBOX_ROOT")
    if not root_setting:
        raise ApplicationError(
            "FOUNDRY_SANDBOX_ROOT must point to the approved sandbox directory",
            type="SandboxRootMissing",
            non_retryable=True,
        )
    try:
        approved_root = Path(root_setting).resolve(strict=True)
        workspace = (approved_root / request.workspace).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ApplicationError(
            "Sandbox root and workspace must exist before task execution",
            type="SandboxPathUnavailable",
            non_retryable=True,
        ) from exc
    try:
        workspace.relative_to(approved_root)
    except ValueError as exc:
        raise ApplicationError(
            "Sandbox workspace must remain inside FOUNDRY_SANDBOX_ROOT",
            type="SandboxWorkspaceOutsideRoot",
            non_retryable=True,
        ) from exc

    started_at = time.monotonic()
    result = SandboxExecutor(approved_root).run(
        request.command,
        workspace,
        timeout_seconds=request.timeout_seconds,
    )
    latency_ms = int((time.monotonic() - started_at) * 1000)
    output_data = {
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "timed_out": result.timed_out,
    }
    with session_factory.begin() as session:
        session.execute(
            insert(AgentStepRecord)
            .values(
                run_id=request.run_id,
                agent="sandbox",
                step_key=step_key,
                input_data={
                    "task_id": request.task_id,
                    "command": request.command,
                    "workspace": request.workspace,
                    "timeout_seconds": request.timeout_seconds,
                },
                output_data=output_data,
                tool_calls=[{"tool": "docker_sandbox", "arguments": request.command}],
                tokens_in=0,
                tokens_out=0,
                cost_usd=Decimal("0"),
                latency_ms=latency_ms,
            )
            .on_conflict_do_nothing(constraint="uq_agent_steps_run_step")
        )
    return output_data


@activity.defn(name="prepare_github_workspace")
def prepare_github_workspace(run_id: str, issue_url: str) -> dict[str, Any]:
    try:
        issue_ref = parse_github_issue_url(issue_url)
    except ValueError as exc:
        raise ApplicationError(
            str(exc), type="InvalidGitHubIssueUrl", non_retryable=True
        ) from exc

    step_key = "github_workspace_prepared"
    session_factory = get_session_factory()
    with session_factory() as session:
        existing_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == step_key,
            )
        )
        if existing_step is not None and existing_step.output_data is not None:
            return existing_step.output_data

    root_setting = os.environ.get("FOUNDRY_SANDBOX_ROOT")
    if not root_setting:
        raise ApplicationError(
            "FOUNDRY_SANDBOX_ROOT must point to the approved workspace directory",
            type="SandboxRootMissing",
            non_retryable=True,
        )
    repository_url = f"https://github.com/{issue_ref.owner}/{issue_ref.repo}.git"
    started_at = time.monotonic()
    workspace = GitWorktreeManager(Path(root_setting)).prepare(run_id, repository_url)
    latency_ms = int((time.monotonic() - started_at) * 1000)
    output_data = {
        "repository": f"{issue_ref.owner}/{issue_ref.repo}",
        "workspace": workspace.relative_path,
        "branch": workspace.branch,
        "commit": workspace.commit,
    }
    with session_factory.begin() as session:
        session.execute(
            insert(AgentStepRecord)
            .values(
                run_id=run_id,
                agent="workspace",
                step_key=step_key,
                input_data={"issue_url": issue_url},
                output_data=output_data,
                tool_calls=[
                    {
                        "tool": "git_worktree_manager",
                        "action": "clone_or_fetch_and_add_worktree",
                    }
                ],
                tokens_in=0,
                tokens_out=0,
                cost_usd=Decimal("0"),
                latency_ms=latency_ms,
            )
            .on_conflict_do_nothing(constraint="uq_agent_steps_run_step")
        )
    return output_data


@activity.defn(name="inventory_github_workspace")
def inventory_github_workspace(run_id: str, relative_workspace: str) -> dict[str, Any]:
    step_key = "repository_inventory_created"
    session_factory = get_session_factory()
    with session_factory() as session:
        existing_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == step_key,
            )
        )
        if existing_step is not None and existing_step.output_data is not None:
            return existing_step.output_data

    root_setting = os.environ.get("FOUNDRY_SANDBOX_ROOT")
    if not root_setting:
        raise ApplicationError(
            "FOUNDRY_SANDBOX_ROOT must point to the approved workspace directory",
            type="SandboxRootMissing",
            non_retryable=True,
        )
    try:
        approved_root = Path(root_setting).resolve(strict=True)
        workspace = (approved_root / relative_workspace).resolve(strict=True)
        workspace.relative_to(approved_root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ApplicationError(
            "Repository workspace must exist inside FOUNDRY_SANDBOX_ROOT",
            type="SandboxWorkspaceUnavailable",
            non_retryable=True,
        ) from exc

    started_at = time.monotonic()
    inventory = build_repository_inventory(workspace)
    latency_ms = int((time.monotonic() - started_at) * 1000)
    output_data = inventory.model_dump(mode="json")
    with session_factory.begin() as session:
        session.execute(
            insert(AgentStepRecord)
            .values(
                run_id=run_id,
                agent="repository",
                step_key=step_key,
                input_data={"workspace": relative_workspace},
                output_data=output_data,
                tool_calls=[{"tool": "git", "arguments": ["ls-files", "-z"]}],
                tokens_in=0,
                tokens_out=0,
                cost_usd=Decimal("0"),
                latency_ms=latency_ms,
            )
            .on_conflict_do_nothing(constraint="uq_agent_steps_run_step")
        )
    return output_data


@activity.defn(name="map_python_repository")
def map_python_repository(run_id: str, relative_workspace: str) -> dict[str, Any]:
    step_key = "python_repository_mapped"
    session_factory = get_session_factory()
    with session_factory() as session:
        existing_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == step_key,
            )
        )
        if existing_step is not None and existing_step.output_data is not None:
            return existing_step.output_data
        inventory_step = session.scalar(
            select(AgentStepRecord).where(
                AgentStepRecord.run_id == run_id,
                AgentStepRecord.step_key == "repository_inventory_created",
            )
        )
        if inventory_step is None or inventory_step.output_data is None:
            raise ApplicationError(
                "A repository inventory must exist before Python mapping",
                type="RepositoryInventoryMissing",
                non_retryable=True,
            )
        try:
            inventory = RepositoryInventory.model_validate(inventory_step.output_data)
        except ValidationError as exc:
            raise ApplicationError(
                "Stored repository inventory is invalid",
                type="InvalidStoredRepositoryInventory",
                non_retryable=True,
            ) from exc

    root_setting = os.environ.get("FOUNDRY_SANDBOX_ROOT")
    if not root_setting:
        raise ApplicationError(
            "FOUNDRY_SANDBOX_ROOT must point to the approved workspace directory",
            type="SandboxRootMissing",
            non_retryable=True,
        )
    try:
        approved_root = Path(root_setting).resolve(strict=True)
        workspace = (approved_root / relative_workspace).resolve(strict=True)
        workspace.relative_to(approved_root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ApplicationError(
            "Repository workspace must exist inside FOUNDRY_SANDBOX_ROOT",
            type="SandboxWorkspaceUnavailable",
            non_retryable=True,
        ) from exc

    python_paths = [item.path for item in inventory.files if item.language == "python"]
    started_at = time.monotonic()
    repository_map = build_python_repository_map(workspace, python_paths)
    latency_ms = int((time.monotonic() - started_at) * 1000)
    output_data = repository_map.model_dump(mode="json")
    with session_factory.begin() as session:
        session.execute(
            insert(AgentStepRecord)
            .values(
                run_id=run_id,
                agent="repository",
                step_key=step_key,
                input_data={"workspace": relative_workspace},
                output_data=output_data,
                tool_calls=[{"tool": "tree_sitter", "language": "python"}],
                tokens_in=0,
                tokens_out=0,
                cost_usd=Decimal("0"),
                latency_ms=latency_ms,
            )
            .on_conflict_do_nothing(constraint="uq_agent_steps_run_step")
        )
    return output_data
