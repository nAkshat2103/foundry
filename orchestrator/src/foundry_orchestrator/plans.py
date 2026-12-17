from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, model_validator

from foundry_orchestrator.llm import LLMRequest
from foundry_orchestrator.specs import IssueSpec


class PlanTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    title: str
    description: str
    depends_on: list[str]


class TaskPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tasks: list[PlanTask]

    @model_validator(mode="after")
    def validate_dependencies_form_a_dag(self) -> TaskPlan:
        if not self.tasks:
            raise ValueError("a task plan must contain at least one task")

        tasks_by_id = {task.task_id: task for task in self.tasks}
        if len(tasks_by_id) != len(self.tasks):
            raise ValueError("task IDs must be unique")

        for task in self.tasks:
            if not task.task_id.strip():
                raise ValueError("task IDs cannot be blank")
            for dependency in task.depends_on:
                if dependency not in tasks_by_id:
                    raise ValueError(f"unknown dependency {dependency!r}")
                if dependency == task.task_id:
                    raise ValueError("a task cannot depend on itself")

        visited: set[str] = set()
        active: set[str] = set()

        def visit(task_id: str) -> None:
            if task_id in active:
                raise ValueError("task dependencies cannot contain cycles")
            if task_id in visited:
                return
            active.add(task_id)
            for dependency in tasks_by_id[task_id].depends_on:
                visit(dependency)
            active.remove(task_id)
            visited.add(task_id)

        for task_id in tasks_by_id:
            visit(task_id)
        return self


def build_task_plan_request(run_id: str, spec: IssueSpec) -> LLMRequest:
    return LLMRequest(
        run_id=run_id,
        step_key="task_plan_generated",
        system_prompt=(
            "Turn the supplied issue spec into a small actionable task plan. "
            "Use stable unique task IDs and list prerequisite task IDs in "
            "depends_on. Do not suggest file paths because repository contents "
            "were not provided. Make tasks independently understandable."
        ),
        user_prompt=(
            f"Issue spec:\n{json.dumps(spec.model_dump(mode='json'), indent=2)}"
        ),
        response_schema=TaskPlan.model_json_schema(),
        response_schema_name="task_plan",
        max_completion_tokens=800,
    )
