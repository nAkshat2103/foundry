# Foundry

Foundry is an early-stage autonomous software factory for Python repositories. Given a public GitHub issue, it fetches the issue, uses Groq to create a typed specification and a dependency-aware task plan with candidate file paths, and records each step through a FastAPI and Temporal workflow backed by PostgreSQL.

The project is under active development. A separate Temporal sandbox-task workflow can execute an explicit command in a constrained container, and issue runs prepare isolated Git worktrees. The issue workflow does not yet generate or execute a coder command.

## Current features

- FastAPI endpoints to start a run and retrieve its status and result.
- One Temporal worker process that fetches public GitHub issues, generates a typed issue specification, inventories the repository, and creates a task DAG with candidate file paths.
- PostgreSQL persistence for runs and audited agent steps.
- One Groq LLM wrapper, configured with the OpenAI Python client, with live and replay modes.
- A Docker executor with network disabled, 512 MB memory, 1 CPU, a process limit, a read-only container root, bounded output, and timeout cleanup.
- A Temporal sandbox-task workflow and worker activity that persist task output and latency in PostgreSQL.
- A shallow cache of each public GitHub repository and a separate `foundry/<run-id>` worktree branch for each run.
- A bounded inventory of Git-tracked file paths and language counts, returned with the run result and stored in the audit log.
- A bounded Tree-sitter map of Python classes, functions, and methods with source line ranges and syntax-error flags.

Redis is not part of the local runtime. Private GitHub issues, syntax-aware repository indexing and search, executing planned tasks through the issue workflow, code changes, and pull request creation are not implemented yet.

## Requirements

- Windows with Docker Desktop using Linux containers, or Linux with Docker Engine
- Python 3.12
- [uv](https://docs.astral.sh/uv/)
- A Groq API key for live issue-spec and task-plan generation

## Run locally on Windows PowerShell

Clone the project and create a local environment file. The file is gitignored; put your own Groq key in it.

```powershell
git clone https://github.com/nAkshat2103/foundry.git
Set-Location foundry
@'
GROQ_API_KEY=replace-with-your-groq-api-key
FOUNDRY_LLM_MODE=live
FOUNDRY_LLM_MODEL=openai/gpt-oss-20b
FOUNDRY_DB_PASSWORD=foundry-local-only
FOUNDRY_DB_PORT=55432
FOUNDRY_DATABASE_URL=postgresql+psycopg://foundry:foundry-local-only@127.0.0.1:55432/foundry
FOUNDRY_SANDBOX_ROOT=../data/sandboxes
'@ | Set-Content .env
notepad .env
```

Start Docker Desktop, then start PostgreSQL and Temporal:

```powershell
docker compose up -d
docker compose ps
```

Wait until `postgres` and `temporal` report healthy and the one-shot `temporal-schema` and `temporal-namespace` services have completed. Apply the Foundry database migration:

```powershell
Set-Location orchestrator
uv run --locked --env-file ..\.env alembic upgrade head
```

Open two more PowerShell windows in the repository. Start the Temporal worker in the first:

```powershell
Set-Location C:\path\to\foundry\orchestrator
uv run --locked --env-file ..\.env foundry-worker
```

Start the API in the second:

```powershell
Set-Location C:\path\to\foundry\api
uv run --locked --env-file ..\.env uvicorn foundry_api.main:app --host 127.0.0.1 --port 8000
```

`uv run` creates each project's virtual environment and installs its locked dependencies on first use.

## Start and inspect a run

Use a public GitHub issue URL. The workflow currently does not support private issues or pull request URLs.

```powershell
$run = Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:8000/runs" `
  -ContentType "application/json" `
  -Body (@{ issue_url = "https://github.com/OWNER/REPO/issues/NUMBER" } | ConvertTo-Json)

$run
Invoke-RestMethod -Uri "http://127.0.0.1:8000/runs/$($run.run_id)"
```

The second command can be repeated while the workflow runs. A completed response includes `result.spec`, `result.plan`, workspace metadata, `result.inventory`, and `result.python_map`. The tracked-path inventory is capped at 2,000 files and 256 KiB of path text. The syntax map contains Python classes, functions, methods, and line ranges; it scans at most 100 Python files, 128 KiB per file, and 2 MiB total source bytes. Planner tasks include `target_files` from a shortlist capped at 80 paths and 8 KiB, plus `target_symbols` from a shortlist capped at 120 symbols and 10 KiB. The Planner can use these locations to make work items more specific; it still does not receive source text or semantic search results. Foundry creates a shallow repository cache under `data/sandboxes/repositories` and a run-specific Git worktree under `data/sandboxes/workspaces`. The workspace branch is named `foundry/<run-id>`. Live runs make requests to GitHub and Groq and are subject to Groq account limits.

## Run checks

```powershell
Set-Location C:\path\to\foundry\orchestrator
uv run --locked pytest
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked mypy src\foundry_orchestrator

Set-Location ..\api
uv run --locked pytest
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked mypy src\foundry_api
```

The workflow integration tests require the local PostgreSQL and Temporal services to be running. The focused sandbox unit tests do not require Docker; a real sandbox command does.

## Stop local services

From the repository root:

```powershell
docker compose down
```

This stops the services and preserves the PostgreSQL data volume. Use `docker compose down -v` only when you intend to delete local database data.
