from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker

from foundry_orchestrator.activities import (
    execute_sandbox_task,
    fetch_github_issue,
    generate_issue_spec,
    generate_task_plan,
    inventory_github_workspace,
    map_python_repository,
    prepare_github_workspace,
    record_run_started,
)
from foundry_orchestrator.sandbox_workflow import FoundrySandboxTaskWorkflow
from foundry_orchestrator.workflow import FoundryRunWorkflow

TASK_QUEUE = "foundry"
WORKER_ACTIVITIES = (
    record_run_started,
    fetch_github_issue,
    generate_issue_spec,
    generate_task_plan,
    prepare_github_workspace,
    inventory_github_workspace,
    map_python_repository,
    execute_sandbox_task,
)


async def run_worker() -> None:
    client = await Client.connect(
        os.environ.get("FOUNDRY_TEMPORAL_ADDRESS", "localhost:7233"),
        namespace=os.environ.get("FOUNDRY_TEMPORAL_NAMESPACE", "foundry"),
    )
    with ThreadPoolExecutor(max_workers=1) as activity_executor:
        worker = Worker(
            client,
            task_queue=TASK_QUEUE,
            activity_executor=activity_executor,
            activities=list(WORKER_ACTIVITIES),
            workflows=[FoundryRunWorkflow, FoundrySandboxTaskWorkflow],
        )
        await worker.run()


def main() -> None:
    asyncio.run(run_worker())
