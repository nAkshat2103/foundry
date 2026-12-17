from __future__ import annotations

import asyncio
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from temporalio.client import Client
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment
from temporalio.worker import Worker

from foundry_orchestrator.activities import (
    execute_sandbox_task,
    prepare_github_workspace,
    record_run_started,
)
from foundry_orchestrator.database import get_session_factory
from foundry_orchestrator.git_workspaces import GitWorkspace
from foundry_orchestrator.models import AgentStepRecord, RunRecord
from foundry_orchestrator.sandbox import SandboxResult
from foundry_orchestrator.sandbox_workflow import FoundrySandboxTaskWorkflow
from foundry_orchestrator.worker import WORKER_ACTIVITIES
from foundry_orchestrator.workflow import FoundryRunWorkflow


class FakeSession:
    def __init__(self, factory: FakeSessionFactory) -> None:
        self.factory = factory

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def begin(self) -> FakeSession:
        return self

    def scalar(self, statement: object) -> object | None:
        del statement
        if self.factory.existing_output is None:
            return None
        return type("ExistingStep", (), {"output_data": self.factory.existing_output})()

    def execute(self, statement: object) -> None:
        del statement
        self.factory.execute_count += 1


class FakeSessionFactory:
    def __init__(self, existing_output: dict[str, Any] | None = None) -> None:
        self.existing_output = existing_output
        self.execute_count = 0
        self.session = FakeSession(self)

    def __call__(self) -> FakeSession:
        return self.session

    def begin(self) -> FakeSession:
        return self.session


def test_activity_runs_and_persists_sandbox_result(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert execute_sandbox_task in WORKER_ACTIVITIES
    workspace = tmp_path / "run-1"
    workspace.mkdir()
    monkeypatch.setenv("FOUNDRY_SANDBOX_ROOT", str(tmp_path))
    session_factory = FakeSessionFactory()
    monkeypatch.setattr(
        "foundry_orchestrator.activities.get_session_factory",
        lambda: session_factory,
    )
    calls: list[tuple[list[str], Path, float]] = []

    class FakeSandboxExecutor:
        def __init__(self, approved_root: Path) -> None:
            assert approved_root == tmp_path.resolve()

        def run(
            self,
            command: list[str],
            task_workspace: Path,
            *,
            timeout_seconds: float,
        ) -> SandboxResult:
            calls.append((command, task_workspace, timeout_seconds))
            return SandboxResult(
                exit_code=0,
                stdout="activity-ok",
                stderr="",
                timed_out=False,
            )

    monkeypatch.setattr(
        "foundry_orchestrator.activities.SandboxExecutor", FakeSandboxExecutor
    )
    result = ActivityEnvironment().run(
        execute_sandbox_task,
        {
            "run_id": "run-1",
            "task_id": "implement",
            "command": ["python", "-c", "print('activity-ok')"],
            "workspace": "run-1",
            "timeout_seconds": 25,
        },
    )

    assert result == {
        "exit_code": 0,
        "stdout": "activity-ok",
        "stderr": "",
        "timed_out": False,
    }
    assert calls == [
        (["python", "-c", "print('activity-ok')"], workspace.resolve(), 25)
    ]
    assert session_factory.execute_count == 1


def test_activity_returns_existing_audit_result_without_rerunning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    workspace = tmp_path / "run-2"
    workspace.mkdir()
    previous_result = {
        "exit_code": 1,
        "stdout": "already recorded",
        "stderr": "",
        "timed_out": False,
    }
    monkeypatch.setenv("FOUNDRY_SANDBOX_ROOT", str(tmp_path))
    session_factory = FakeSessionFactory(existing_output=previous_result)
    monkeypatch.setattr(
        "foundry_orchestrator.activities.get_session_factory",
        lambda: session_factory,
    )
    monkeypatch.setattr(
        "foundry_orchestrator.activities.SandboxExecutor",
        lambda _: pytest.fail("a persisted sandbox step must not execute twice"),
    )

    result = ActivityEnvironment().run(
        execute_sandbox_task,
        {
            "run_id": "run-2",
            "task_id": "implement",
            "command": ["python", "-c", "pass"],
            "workspace": "run-2",
        },
    )

    assert result == previous_result
    assert session_factory.execute_count == 0


@pytest.mark.parametrize("workspace", ["../outside", "C:\\outside", "/outside"])
def test_activity_rejects_workspace_path_escape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, workspace: str
) -> None:
    monkeypatch.setenv("FOUNDRY_SANDBOX_ROOT", str(tmp_path))

    with pytest.raises(ApplicationError) as error:
        ActivityEnvironment().run(
            execute_sandbox_task,
            {
                "run_id": "run-3",
                "task_id": "implement",
                "command": ["python", "-c", "pass"],
                "workspace": workspace,
            },
        )

    assert error.value.type == "InvalidSandboxTaskRequest"


def test_workspace_activity_persists_relative_worktree_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run_id = "run-workspace"
    issue_url = "https://github.com/example/project/issues/21"
    monkeypatch.setenv("FOUNDRY_SANDBOX_ROOT", str(tmp_path))
    session_factory = FakeSessionFactory()
    monkeypatch.setattr(
        "foundry_orchestrator.activities.get_session_factory",
        lambda: session_factory,
    )
    prepared = GitWorkspace(
        workspace_path=tmp_path / "workspaces" / run_id,
        relative_path=f"workspaces/{run_id}",
        branch=f"foundry/{run_id}",
        commit="abc123",
    )

    class FakeGitWorktreeManager:
        def __init__(self, root: Path) -> None:
            assert root == tmp_path

        def prepare(self, requested_run_id: str, repository_url: str) -> GitWorkspace:
            assert requested_run_id == run_id
            assert repository_url == "https://github.com/example/project.git"
            return prepared

    monkeypatch.setattr(
        "foundry_orchestrator.activities.GitWorktreeManager",
        FakeGitWorktreeManager,
    )

    result = ActivityEnvironment().run(
        prepare_github_workspace,
        run_id,
        issue_url,
    )

    assert result == {
        "repository": "example/project",
        "workspace": f"workspaces/{run_id}",
        "branch": f"foundry/{run_id}",
        "commit": "abc123",
    }
    assert session_factory.execute_count == 1


def test_sandbox_activity_executes_through_temporal_and_persists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = f"sandbox-test-{uuid4()}"
    task_queue = f"foundry-sandbox-test-{uuid4().hex}"
    repo_root = Path.cwd().parent
    sandbox_root = repo_root / "data" / "sandbox-activity-tests"
    workspace = sandbox_root / run_id
    workspace.mkdir(parents=True, exist_ok=False)
    monkeypatch.setenv("FOUNDRY_SANDBOX_ROOT", str(sandbox_root))
    request = {
        "run_id": run_id,
        "task_id": "temporal-smoke",
        "command": ["python", "-c", "print('temporal-sandbox-ok')"],
        "workspace": run_id,
        "timeout_seconds": 20,
    }

    async def execute() -> dict[str, Any]:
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
                workflows=[FoundryRunWorkflow, FoundrySandboxTaskWorkflow],
            ):
                return await client.execute_workflow(
                    "FoundrySandboxTaskWorkflow",
                    request,
                    id=run_id,
                    task_queue=task_queue,
                )

    try:
        record_run_started(run_id, "https://github.com/example/project/issues/99")
        result = asyncio.run(execute())
        assert result == {
            "exit_code": 0,
            "stdout": "temporal-sandbox-ok\n",
            "stderr": "",
            "timed_out": False,
        }
        with get_session_factory()() as session:
            audit = session.scalar(
                select(AgentStepRecord).where(
                    AgentStepRecord.run_id == run_id,
                    AgentStepRecord.step_key == "sandbox_task_temporal-smoke",
                )
            )
        assert audit is not None
        assert audit.output_data == result
        assert audit.input_data["task_id"] == "temporal-smoke"
    finally:
        with get_session_factory().begin() as session:
            session.execute(delete(RunRecord).where(RunRecord.id == run_id))
        shutil.rmtree(workspace, ignore_errors=True)
