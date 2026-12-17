from __future__ import annotations

import pytest
from pydantic import ValidationError

from foundry_orchestrator.plans import TaskPlan


def test_task_plan_accepts_a_valid_dependency_graph() -> None:
    plan = TaskPlan.model_validate(
        {
            "tasks": [
                {
                    "task_id": "define-contract",
                    "title": "Define the contract",
                    "description": "Agree on the public interface.",
                    "depends_on": [],
                },
                {
                    "task_id": "implement",
                    "title": "Implement the behavior",
                    "description": "Build the feature after the contract is set.",
                    "depends_on": ["define-contract"],
                },
            ]
        }
    )

    assert plan.tasks[1].depends_on == ["define-contract"]


@pytest.mark.parametrize(
    "tasks",
    [
        [],
        [
            {"task_id": "same", "title": "A", "description": "A", "depends_on": []},
            {"task_id": "same", "title": "B", "description": "B", "depends_on": []},
        ],
        [
            {
                "task_id": "a",
                "title": "A",
                "description": "A",
                "depends_on": ["missing"],
            }
        ],
        [
            {
                "task_id": "a",
                "title": "A",
                "description": "A",
                "depends_on": ["b"],
            },
            {
                "task_id": "b",
                "title": "B",
                "description": "B",
                "depends_on": ["a"],
            },
        ],
    ],
)
def test_task_plan_rejects_invalid_dependency_graphs(
    tasks: list[dict[str, object]],
) -> None:
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({"tasks": tasks})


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
    }
