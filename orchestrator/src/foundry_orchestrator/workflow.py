from datetime import timedelta
from typing import Any, cast

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn(name="FoundryRunWorkflow")
class FoundryRunWorkflow:
    @workflow.run
    async def run(self, issue_url: str) -> dict[str, Any]:
        await workflow.execute_activity(
            "record_run_started",
            args=[workflow.info().workflow_id, issue_url],
            start_to_close_timeout=timedelta(seconds=30),
        )
        await workflow.execute_activity(
            "fetch_github_issue",
            args=[workflow.info().workflow_id, issue_url],
            start_to_close_timeout=timedelta(seconds=30),
        )
        run_id = workflow.info().workflow_id
        spec = await workflow.execute_activity(
            "generate_issue_spec",
            args=[run_id],
            start_to_close_timeout=timedelta(minutes=2),
        )
        if workflow.patched("planner-receives-repository-paths"):
            workspace = await workflow.execute_activity(
                "prepare_github_workspace",
                args=[run_id, issue_url],
                start_to_close_timeout=timedelta(minutes=12),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            inventory = await workflow.execute_activity(
                "inventory_github_workspace",
                args=[run_id, cast(dict[str, Any], workspace)["workspace"]],
                start_to_close_timeout=timedelta(minutes=2),
            )
            if workflow.patched("python-repository-map"):
                python_map = await workflow.execute_activity(
                    "map_python_repository",
                    args=[run_id, cast(dict[str, Any], workspace)["workspace"]],
                    start_to_close_timeout=timedelta(minutes=2),
                )
            else:
                python_map = None
            if workflow.patched("planner-receives-symbol-context"):
                plan = await workflow.execute_activity(
                    "generate_task_plan",
                    args=[run_id, True],
                    start_to_close_timeout=timedelta(minutes=2),
                )
            else:
                plan = await workflow.execute_activity(
                    "generate_task_plan",
                    args=[run_id],
                    start_to_close_timeout=timedelta(minutes=2),
                )
        else:
            plan = await workflow.execute_activity(
                "generate_task_plan",
                args=[run_id],
                start_to_close_timeout=timedelta(minutes=2),
            )
            workspace = await workflow.execute_activity(
                "prepare_github_workspace",
                args=[run_id, issue_url],
                start_to_close_timeout=timedelta(minutes=12),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            inventory = await workflow.execute_activity(
                "inventory_github_workspace",
                args=[run_id, cast(dict[str, Any], workspace)["workspace"]],
                start_to_close_timeout=timedelta(minutes=2),
            )
            python_map = None
        return {
            "spec": cast(dict[str, Any], spec),
            "plan": cast(dict[str, Any], plan),
            "workspace": cast(dict[str, Any], workspace),
            "inventory": cast(dict[str, Any], inventory),
            "python_map": cast(dict[str, Any] | None, python_map),
        }
