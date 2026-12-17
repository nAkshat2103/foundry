from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast

from httpx import ASGITransport, AsyncClient
from temporalio.client import Client

from foundry_api.main import create_app


class FakeWorkflowHandle:
    async def describe(self) -> SimpleNamespace:
        return SimpleNamespace(status=SimpleNamespace(name="COMPLETED"))

    async def result(self) -> dict[str, object]:
        return {
            "spec": {
                "summary": "Add a sample feature.",
                "acceptance_criteria": ["The feature works."],
                "open_questions": [],
            },
            "plan": {
                "tasks": [
                    {
                        "task_id": "implement",
                        "title": "Implement the feature",
                        "description": "Add the requested behavior.",
                        "depends_on": [],
                    }
                ]
            },
        }


class FakeTemporalClient:
    def __init__(self) -> None:
        self.started: tuple[str, str, str, str] | None = None

    async def start_workflow(
        self,
        workflow: str,
        issue_url: str,
        *,
        id: str,
        task_queue: str,
    ) -> SimpleNamespace:
        self.started = (workflow, issue_url, id, task_queue)
        return SimpleNamespace(id=id)

    def get_workflow_handle(self, workflow_id: str) -> FakeWorkflowHandle:
        return FakeWorkflowHandle()


def test_start_and_get_run_use_temporal_contract() -> None:
    fake_client = FakeTemporalClient()

    async def client_factory() -> Client:
        return cast(Client, fake_client)

    async def exercise_api() -> None:
        app = create_app(client_factory)
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                response = await client.post(
                    "/runs",
                    json={"issue_url": "https://github.com/example/project/issues/7"},
                )
                assert response.status_code == 202
                run_id = response.json()["run_id"]
                assert response.json()["status"] == "started"
                assert fake_client.started is not None
                workflow_type, issue_url, workflow_id, task_queue = fake_client.started
                assert workflow_type == "FoundryRunWorkflow"
                assert issue_url == "https://github.com/example/project/issues/7"
                assert workflow_id == run_id
                assert task_queue == "foundry"

                status = await client.get(f"/runs/{run_id}")
                assert status.status_code == 200
                assert status.json() == {
                    "run_id": run_id,
                    "status": "completed",
                    "result": {
                        "spec": {
                            "summary": "Add a sample feature.",
                            "acceptance_criteria": ["The feature works."],
                            "open_questions": [],
                        },
                        "plan": {
                            "tasks": [
                                {
                                    "task_id": "implement",
                                    "title": "Implement the feature",
                                    "description": "Add the requested behavior.",
                                    "depends_on": [],
                                }
                            ]
                        },
                    },
                }

    asyncio.run(exercise_api())


def test_start_run_rejects_non_url_issue() -> None:
    async def client_factory() -> Client:
        return cast(Client, FakeTemporalClient())

    async def exercise_api() -> None:
        app = create_app(client_factory)
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                response = await client.post("/runs", json={"issue_url": "not-a-url"})

        assert response.status_code == 422

    asyncio.run(exercise_api())
