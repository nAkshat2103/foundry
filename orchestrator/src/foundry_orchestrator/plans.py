from __future__ import annotations

import json
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, model_validator

from foundry_orchestrator.llm import LLMRequest
from foundry_orchestrator.python_map import PlannerSymbolCandidate
from foundry_orchestrator.specs import IssueSpec


class PlanTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    title: str
    description: str
    depends_on: list[str]
    target_files: list[str]
    target_symbols: list[PlannerSymbolCandidate]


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
            if len(task.target_files) != len(set(task.target_files)):
                raise ValueError("target file paths must be unique within a task")
            if any(
                not path.strip()
                or PurePosixPath(path).is_absolute()
                or ".." in PurePosixPath(path).parts
                for path in task.target_files
            ):
                raise ValueError("target file paths must be safe relative paths")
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


def build_task_plan_request(
    run_id: str,
    spec: IssueSpec,
    candidate_paths: list[str],
    candidate_symbols: list[PlannerSymbolCandidate],
) -> LLMRequest:
    return LLMRequest(
        run_id=run_id,
        step_key="task_plan_generated",
        system_prompt=(
            "Turn the supplied issue spec into a small actionable task plan. "
            "Use stable unique task IDs and list prerequisite task IDs in "
            "depends_on. For each task, provide target_files using only paths "
            "from the supplied candidate path list; use an empty list when no "
            "candidate applies. For target_symbols, select only exact symbol "
            "objects from the supplied symbol list; use an empty list when no "
            "symbol applies. Make tasks independently understandable."
        ),
        user_prompt=(
            f"Issue spec:\n{json.dumps(spec.model_dump(mode='json'), indent=2)}\n\n"
            f"Candidate repository paths:\n{json.dumps(candidate_paths, indent=2)}\n\n"
            "Candidate repository symbols:\n"
            f"{
                json.dumps(
                    [item.model_dump(mode='json') for item in candidate_symbols],
                    indent=2,
                )
            }"
        ),
        response_schema=TaskPlan.model_json_schema(),
        response_schema_name="task_plan",
        max_completion_tokens=800,
    )


def validate_task_plan_paths(plan: TaskPlan, candidate_paths: list[str]) -> None:
    available_paths = set(candidate_paths)
    if any(
        path not in available_paths for task in plan.tasks for path in task.target_files
    ):
        raise ValueError("task target paths must come from the supplied candidates")


def validate_task_plan_symbols(
    plan: TaskPlan, candidate_symbols: list[PlannerSymbolCandidate]
) -> None:
    available_symbols = {item.model_dump_json() for item in candidate_symbols}
    if any(
        symbol.model_dump_json() not in available_symbols
        for task in plan.tasks
        for symbol in task.target_symbols
    ):
        raise ValueError("task target symbols must come from the supplied candidates")
