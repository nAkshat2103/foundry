"""Create isolated Git worktrees for Foundry runs."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


class GitWorktreeError(RuntimeError):
    """Raised when a repository cannot be prepared as an isolated worktree."""


@dataclass(frozen=True)
class GitWorkspace:
    workspace_path: Path
    relative_path: str
    branch: str
    commit: str


class GitWorktreeManager:
    def __init__(
        self,
        root: Path,
        *,
        git_executable: str = "git",
        command_timeout_seconds: int = 300,
    ) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve(strict=True)
        self.repositories_root = self.root / "repositories"
        self.workspaces_root = self.root / "workspaces"
        self.repositories_root.mkdir(exist_ok=True)
        self.workspaces_root.mkdir(exist_ok=True)
        self.git_executable = git_executable
        self.command_timeout_seconds = command_timeout_seconds

    def prepare(self, run_id: str, repository_url: str) -> GitWorkspace:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", run_id):
            raise ValueError("run_id contains unsafe path or branch characters")
        if not repository_url:
            raise ValueError("repository_url must not be empty")

        repository_key = hashlib.sha256(repository_url.encode("utf-8")).hexdigest()[:24]
        repository_path = self.repositories_root / f"{repository_key}.git"
        workspace_path = self.workspaces_root / run_id
        self._assert_managed_path(repository_path, self.repositories_root)
        self._assert_managed_path(workspace_path, self.workspaces_root)
        branch = f"foundry/{run_id}"

        if repository_path.exists():
            self._validate_cached_repository(repository_path, repository_url)
            self._run(
                "--git-dir",
                str(repository_path),
                "fetch",
                "--depth=1",
                "--no-tags",
                "--quiet",
                "origin",
                "HEAD",
            ).stdout.strip()
            base_commit = self._run(
                "--git-dir", str(repository_path), "rev-parse", "FETCH_HEAD"
            ).stdout.strip()
        else:
            try:
                self._run(
                    "clone",
                    "--bare",
                    "--depth=1",
                    "--no-tags",
                    "--quiet",
                    repository_url,
                    str(repository_path),
                )
            except GitWorktreeError:
                if repository_path.exists() and not repository_path.is_symlink():
                    self._assert_managed_path(repository_path, self.repositories_root)
                    self._remove_path(repository_path)
                raise
            base_commit = self._run(
                "--git-dir", str(repository_path), "rev-parse", "HEAD"
            ).stdout.strip()

        if workspace_path.exists() or workspace_path.is_symlink():
            self._assert_managed_path(workspace_path, self.workspaces_root)
            self._validate_existing_worktree(workspace_path, branch)
            commit = self._run(
                "-C", str(workspace_path), "rev-parse", "HEAD"
            ).stdout.strip()
            return self._workspace(workspace_path, branch, commit)

        branch_ref = f"refs/heads/{branch}"
        branch_exists = (
            self._run(
                "--git-dir",
                str(repository_path),
                "show-ref",
                "--verify",
                "--quiet",
                branch_ref,
                check=False,
            ).returncode
            == 0
        )
        if branch_exists:
            self._run(
                "--git-dir",
                str(repository_path),
                "worktree",
                "add",
                "--quiet",
                str(workspace_path),
                branch,
            )
        else:
            self._run(
                "--git-dir",
                str(repository_path),
                "worktree",
                "add",
                "--quiet",
                "-b",
                branch,
                str(workspace_path),
                base_commit,
            )

        self._validate_existing_worktree(workspace_path, branch)
        commit = self._run(
            "-C", str(workspace_path), "rev-parse", "HEAD"
        ).stdout.strip()
        return self._workspace(workspace_path, branch, commit)

    def _validate_cached_repository(self, repository_path: Path, url: str) -> None:
        self._assert_managed_path(repository_path, self.repositories_root)
        bare = self._run(
            "--git-dir", str(repository_path), "rev-parse", "--is-bare-repository"
        ).stdout.strip()
        remote = self._run(
            "--git-dir", str(repository_path), "remote", "get-url", "origin"
        ).stdout.strip()
        if bare != "true" or remote != url:
            raise GitWorktreeError("cached repository does not match the requested URL")

    def _validate_existing_worktree(self, path: Path, branch: str) -> None:
        top_level = self._run(
            "-C", str(path), "rev-parse", "--show-toplevel"
        ).stdout.strip()
        current_branch = self._run(
            "-C", str(path), "branch", "--show-current"
        ).stdout.strip()
        if Path(top_level).resolve(strict=True) != path.resolve(strict=True):
            raise GitWorktreeError("existing path is not the expected worktree")
        if current_branch != branch:
            raise GitWorktreeError("existing worktree is on an unexpected branch")

    def _workspace(self, path: Path, branch: str, commit: str) -> GitWorkspace:
        relative_path = path.resolve(strict=True).relative_to(self.root).as_posix()
        return GitWorkspace(
            workspace_path=path.resolve(strict=True),
            relative_path=relative_path,
            branch=branch,
            commit=commit,
        )

    @staticmethod
    def _assert_managed_path(path: Path, parent: Path) -> None:
        resolved_parent = parent.resolve(strict=True)
        resolved_path = path.resolve(strict=False)
        try:
            resolved_path.relative_to(resolved_parent)
        except ValueError as exc:
            raise GitWorktreeError("managed path escaped its configured root") from exc

    @staticmethod
    def _remove_path(path: Path) -> None:
        if path.is_symlink():
            path.unlink()
        elif path.is_dir():
            for child in path.iterdir():
                if child.is_dir() and not child.is_symlink():
                    GitWorktreeManager._remove_path(child)
                else:
                    child.unlink()
            path.rmdir()
        else:
            path.unlink()

    def _run(
        self, *arguments: str, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment.update(
            {
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        for variable in tuple(environment):
            if variable in {
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_CONFIG_COUNT",
                "GIT_CONFIG_PARAMETERS",
            } or variable.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
                environment.pop(variable, None)

        try:
            result = subprocess.run(
                [self.git_executable, "-c", "core.longpaths=true", *arguments],
                capture_output=True,
                check=False,
                encoding="utf-8",
                errors="replace",
                env=environment,
                timeout=self.command_timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitWorktreeError("git command exceeded its timeout") from exc
        except OSError as exc:
            raise GitWorktreeError("could not start the git executable") from exc

        if check and result.returncode != 0:
            detail = result.stderr[-2000:].strip()
            raise GitWorktreeError(
                f"git command failed with exit code {result.returncode}: {detail}"
            )
        return result
