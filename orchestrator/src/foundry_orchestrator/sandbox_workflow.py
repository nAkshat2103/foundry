from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn(name="FoundrySandboxTaskWorkflow")
class FoundrySandboxTaskWorkflow:
    @workflow.run
    async def run(self, request: dict[str, Any]) -> dict[str, Any]:
        result = await workflow.execute_activity(
            "execute_sandbox_task",
            request,
            start_to_close_timeout=timedelta(minutes=6),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
        return cast(dict[str, Any], result)
