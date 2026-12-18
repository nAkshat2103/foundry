from __future__ import annotations

import subprocess
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, ConfigDict

MAX_INVENTORY_FILES = 2_000
MAX_INVENTORY_PATH_BYTES = 256 * 1024
MAX_PLANNER_CANDIDATE_FILES = 80
MAX_PLANNER_CANDIDATE_PATH_BYTES = 8 * 1024

_LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".sh": "shell",
    ".sql": "sql",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".md": "markdown",
}


class RepositoryFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    language: str


class RepositoryInventory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_count: int
    files: list[RepositoryFile]
    language_counts: dict[str, int]
    truncated: bool


def classify_language(path: str) -> str:
    return _LANGUAGES.get(Path(path).suffix.lower(), "other")


def planner_file_candidates(inventory: RepositoryInventory) -> list[str]:
    excluded_directories = {".venv", "build", "dist", "vendor"}
    python_paths = [
        item.path
        for item in inventory.files
        if item.language == "python"
        and not excluded_directories.intersection(
            part.lower() for part in Path(item.path).parts
        )
    ]
    root_context_paths = [
        item.path
        for item in inventory.files
        if item.path.lower() in {"readme.md", "pyproject.toml", "setup.cfg", "tox.ini"}
    ]

    def priority(path: str) -> tuple[int, str]:
        parts = Path(path).parts
        if any(part.lower() in {"test", "tests"} for part in parts):
            return (1, path)
        return (0, path)

    ordered = sorted(set(python_paths), key=priority) + sorted(set(root_context_paths))
    candidates: list[str] = []
    path_bytes = 0
    for path in ordered:
        encoded_size = len(path.encode("utf-8"))
        if len(candidates) >= MAX_PLANNER_CANDIDATE_FILES:
            break
        if path_bytes + encoded_size > MAX_PLANNER_CANDIDATE_PATH_BYTES:
            break
        candidates.append(path)
        path_bytes += encoded_size
    return candidates


def build_repository_inventory(workspace: Path) -> RepositoryInventory:
    process = subprocess.Popen(
        ["git", "-C", str(workspace), "ls-files", "-z"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout is not None
    files: list[RepositoryFile] = []
    path_bytes = 0
    truncated = False
    pending = bytearray()
    stop_reading = False
    while chunk := process.stdout.read(64 * 1024):
        pending.extend(chunk)
        if len(pending) > MAX_INVENTORY_PATH_BYTES and b"\0" not in pending:
            truncated = True
            process.terminate()
            stop_reading = True
            break
        while b"\0" in pending:
            separator = pending.index(0)
            raw_path = bytes(pending[:separator])
            del pending[: separator + 1]
            if not raw_path:
                continue
            if (
                len(files) >= MAX_INVENTORY_FILES
                or path_bytes + len(raw_path) > MAX_INVENTORY_PATH_BYTES
            ):
                truncated = True
                process.terminate()
                stop_reading = True
                break
            path = raw_path.decode("utf-8", errors="replace")
            files.append(RepositoryFile(path=path, language=classify_language(path)))
            path_bytes += len(raw_path)
        if stop_reading:
            break

    if process.poll() is None:
        process.wait(timeout=5)
    stderr = (
        process.stderr.read().decode("utf-8", errors="replace")
        if process.stderr
        else ""
    )
    if not truncated and process.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {stderr.strip()}")

    counts = Counter(item.language for item in files)
    return RepositoryInventory(
        file_count=len(files),
        files=files,
        language_counts=dict(sorted(counts.items())),
        truncated=truncated,
    )
