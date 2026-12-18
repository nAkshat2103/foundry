from __future__ import annotations

import pytest
from pydantic import ValidationError

from foundry_orchestrator.plans import (
    TaskPlan,
    validate_task_plan_paths,
    validate_task_plan_symbols,
)
from foundry_orchestrator.python_map import PlannerSymbolCandidate


def test_task_plan_accepts_a_valid_dependency_graph() -> None:
    plan = TaskPlan.model_validate(
        {
            "tasks": [
                {
                    "task_id": "define-contract",
                    "title": "Define the contract",
                    "description": "Agree on the public interface.",
                    "depends_on": [],
                    "target_files": ["src/main.py"],
                    "target_symbols": [],
                },
                {
                    "task_id": "implement",
                    "title": "Implement the behavior",
                    "description": "Build the feature after the contract is set.",
                    "depends_on": ["define-contract"],
                    "target_files": ["src/main.py", "tests/test_main.py"],
                    "target_symbols": [],
                },
            ]
        }
    )

    assert plan.tasks[1].depends_on == ["define-contract"]
    assert plan.tasks[1].target_files == ["src/main.py", "tests/test_main.py"]


@pytest.mark.parametrize(
    "tasks",
    [
        [],
        [
            {
                "task_id": "same",
                "title": "A",
                "description": "A",
                "depends_on": [],
                "target_files": [],
                "target_symbols": [],
            },
            {
                "task_id": "same",
                "title": "B",
                "description": "B",
                "depends_on": [],
                "target_files": [],
                "target_symbols": [],
            },
        ],
        [
            {
                "task_id": "a",
                "title": "A",
                "description": "A",
                "depends_on": ["missing"],
                "target_files": [],
                "target_symbols": [],
            }
        ],
        [
            {
                "task_id": "a",
                "title": "A",
                "description": "A",
                "depends_on": ["b"],
                "target_files": [],
                "target_symbols": [],
            },
            {
                "task_id": "b",
                "title": "B",
                "description": "B",
                "depends_on": ["a"],
                "target_files": [],
                "target_symbols": [],
            },
        ],
    ],
)
def test_task_plan_rejects_invalid_dependency_graphs(
    tasks: list[dict[str, object]],
) -> None:
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({"tasks": tasks})


@pytest.mark.parametrize("path", ["../outside.py", "/absolute.py", "  "])
def test_task_plan_rejects_unsafe_target_paths(path: str) -> None:
    with pytest.raises(ValidationError, match="safe relative paths"):
        TaskPlan.model_validate(
            {
                "tasks": [
                    {
                        "task_id": "inspect",
                        "title": "Inspect files",
                        "description": "Inspect the selected path.",
                        "depends_on": [],
                        "target_files": [path],
                        "target_symbols": [],
                    }
                ]
            }
        )


def test_task_plan_schema_is_strict_and_closed() -> None:
    schema = TaskPlan.model_json_schema()
    task_schema = schema["$defs"]["PlanTask"]

    assert schema["additionalProperties"] is False
    assert schema["required"] == ["tasks"]
    assert task_schema["additionalProperties"] is False
    assert set(task_schema["required"]) == {
        "task_id",
        "title",
        "description",
        "depends_on",
        "target_files",
        "target_symbols",
    }


def test_task_plan_paths_must_come_from_the_candidate_list() -> None:
    plan = TaskPlan.model_validate(
        {
            "tasks": [
                {
                    "task_id": "implement",
                    "title": "Implement feature",
                    "description": "Update the application.",
                    "depends_on": [],
                    "target_files": ["src/app.py"],
                    "target_symbols": [],
                }
            ]
        }
    )

    with pytest.raises(ValueError, match="supplied candidates"):
        validate_task_plan_paths(plan, ["src/other.py"])


def test_task_plan_symbols_must_come_from_the_candidate_list() -> None:
    symbol = PlannerSymbolCandidate(
        path="src/app.py", kind="function", name="run", line=4, end_line=6
    )
    plan = TaskPlan.model_validate(
        {
            "tasks": [
                {
                    "task_id": "implement",
                    "title": "Implement feature",
                    "description": "Update the selected function.",
                    "depends_on": [],
                    "target_files": ["src/app.py"],
                    "target_symbols": [symbol.model_dump(mode="json")],
                }
            ]
        }
    )

    with pytest.raises(ValueError, match="supplied candidates"):
        validate_task_plan_symbols(plan, [])
