# Orchestrator

Temporal workflows and activities for Foundry. The worker is one process and owns
external provider calls and application database writes.

Runs fetch public GitHub issue data, generate a typed spec, then generate a
validated task DAG. The workflow stores each step in `agent_steps` and returns
both the spec and plan through the API. The GitHub activity sends no token;
`GITHUB_TOKEN` is reserved for future private issue support. The client accepts
an optional token so private access can be added without putting credentials in
workflow inputs.

## Sandbox executor

`foundry_orchestrator.sandbox.SandboxExecutor` runs one command in Docker. Give
it an approved root and a workspace within that root. It disables networking,
limits the container to 512 MB, 1 CPU, and 64 processes, makes the container
root read-only, drops capabilities, bounds output, and removes the container if
the timeout expires. The Temporal workflow does not invoke the executor yet.

## Local LLM configuration

Copy the root `.env.example` to `.env`, then set `GROQ_API_KEY` in `.env`. The
root `.gitignore` excludes `.env`. The default model is `openai/gpt-oss-20b`;
`FOUNDRY_LLM_MODE` defaults to `live`. Set it to `replay` to use a saved cassette
under `data/llm-recordings` without contacting Groq. Token price variables in
`.env` control the USD cost estimate recorded with each step.

From the repository root, launch the worker in PowerShell with:

```powershell
cd orchestrator
uv run --env-file ..\.env foundry-worker
```

Start a run through the API as usual. Once complete, `GET /runs/{run_id}` returns
`result.spec` and `result.plan`.
