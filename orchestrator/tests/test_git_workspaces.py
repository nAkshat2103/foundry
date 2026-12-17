from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from foundry_orchestrator.git_workspaces import GitWorktreeManager


def initialize_repository(path: Path) -> None:
    path.mkdir()
    subprocess.run(["git", "init", "--initial-branch=main", str(path)], check=True)
    subprocess.run(
        ["git", "-C", str(path), "config", "user.name", "Foundry Test"], check=True
    )
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "foundry-test@example.com"],
        check=True,
    )
    (path / "README.md").write_text("sample target\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
    subprocess.run(
        ["git", "-C", str(path), "commit", "-m", "initial commit"], check=True
    )


def test_prepare_creates_isolated_reusable_worktrees() -> None:
    test_root = Path(__file__).resolve().parents[2] / "data" / "git-worktree-tests"
    test_root.mkdir(parents=True, exist_ok=True)
    test_root = test_root / uuid4().hex
    test_root.mkdir()
    try:
        source = test_root / "source"
        initialize_repository(source)
        manager = GitWorktreeManager(test_root / "managed")

        first = manager.prepare("run-one", source.as_uri())
        second = manager.prepare("run-two", source.as_uri())
        first_again = manager.prepare("run-one", source.as_uri())

        assert first.workspace_path != second.workspace_path
        assert first.relative_path == "workspaces/run-one"
        assert first.branch == "foundry/run-one"
        assert first.commit == second.commit
        assert first_again == first
        assert (first.workspace_path / "README.md").read_text(encoding="utf-8") == (
            "sample target\n"
        )
        assert (second.workspace_path / "README.md").exists()
        repositories = list((test_root / "managed" / "repositories").glob("*.git"))
        assert len(repositories) == 1
    finally:
        shutil.rmtree(test_root, ignore_errors=True)


@pytest.mark.parametrize("run_id", ["../outside", "run/branch", "-bad"])
def test_rejects_unsafe_run_ids(tmp_path: Path, run_id: str) -> None:
    manager = GitWorktreeManager(tmp_path / "managed")

    with pytest.raises(ValueError, match="unsafe"):
        manager.prepare(run_id, "https://github.com/example/project.git")
