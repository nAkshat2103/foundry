from __future__ import annotations

import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, HttpUrl
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

WORKFLOW_TYPE = "FoundryRunWorkflow"
TASK_QUEUE = "foundry"


async def connect_temporal() -> Client:
    return await Client.connect(
        os.environ.get("FOUNDRY_TEMPORAL_ADDRESS", "localhost:7233"),
        namespace=os.environ.get("FOUNDRY_TEMPORAL_NAMESPACE", "foundry"),
    )


class RunRequest(BaseModel):
    issue_url: HttpUrl


class RunResponse(BaseModel):
    run_id: str
    status: str
    result: dict[str, Any] | None = None


def create_app(
    client_factory: Callable[[], Awaitable[Client]] = connect_temporal,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.temporal_client = await client_factory()
        yield

    app = FastAPI(title="Foundry API", lifespan=lifespan)

    @app.post("/runs", response_model=RunResponse, status_code=202)
    async def start_run(payload: RunRequest, request: Request) -> RunResponse:
        run_id = f"foundry-{uuid4()}"
        handle = await request.app.state.temporal_client.start_workflow(
            WORKFLOW_TYPE,
            str(payload.issue_url),
            id=run_id,
            task_queue=TASK_QUEUE,
        )
        return RunResponse(run_id=handle.id, status="started")

    @app.get("/runs/{run_id}", response_model=RunResponse)
    async def get_run(run_id: str, request: Request) -> RunResponse:
        handle = request.app.state.temporal_client.get_workflow_handle(run_id)
        try:
            description = await handle.describe()
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                raise HTTPException(status_code=404, detail="Run not found") from exc
            raise
        status = description.status.name.lower()
        result = await handle.result() if status == "completed" else None
        return RunResponse(
            run_id=run_id,
            status=status,
            result=result,
        )

    return app


app = create_app()
