from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker

from foundry_orchestrator.activities import (
    fetch_github_issue,
    generate_issue_spec,
    generate_task_plan,
    record_run_started,
)
from foundry_orchestrator.workflow import FoundryRunWorkflow

TASK_QUEUE = "foundry"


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
            activities=[
                record_run_started,
                fetch_github_issue,
                generate_issue_spec,
                generate_task_plan,
            ],
            workflows=[FoundryRunWorkflow],
        )
        await worker.run()


def main() -> None:
    asyncio.run(run_worker())
