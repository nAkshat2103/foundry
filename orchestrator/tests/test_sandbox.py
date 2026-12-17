from __future__ import annotations

import io
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from foundry_orchestrator.sandbox import SandboxExecutor


class FakeProcess:
    def __init__(
        self,
        stdout: bytes = b"ok",
        stderr: bytes = b"",
        exit_code: int = 0,
    ) -> None:
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self.returncode: int | None = None
        self._exit_code = exit_code

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = self._exit_code
        return self._exit_code

    def kill(self) -> None:
        self.returncode = -9


def test_run_uses_isolated_docker_options_and_returns_output(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    process = FakeProcess(stdout=b"done", stderr=b"warning", exit_code=3)
    with patch(
        "foundry_orchestrator.sandbox.subprocess.Popen", return_value=process
    ) as popen:
        executor = SandboxExecutor(tmp_path)
        result = executor.run(["python", "-c", "print('done')"], workspace)

    args = popen.call_args.args[0]
    assert "--network" in args and args[args.index("--network") + 1] == "none"
    assert "--memory" in args and args[args.index("--memory") + 1] == "512m"
    assert "--cpus" in args and args[args.index("--cpus") + 1] == "1"
    assert "--pids-limit" in args and args[args.index("--pids-limit") + 1] == "64"
    assert "--read-only" in args
    assert "--cap-drop" in args and args[args.index("--cap-drop") + 1] == "ALL"
    mount = args[args.index("--mount") + 1]
    assert mount.startswith("type=bind,source=")
    assert mount.endswith(",target=/workspace")
    assert result.exit_code == 3
    assert result.stdout == "done"
    assert result.stderr == "warning"
    assert not result.timed_out


def test_run_bounds_stdout_and_stderr(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    process = FakeProcess(stdout=b"123456", stderr=b"abcdef")
    with patch("foundry_orchestrator.sandbox.subprocess.Popen", return_value=process):
        result = SandboxExecutor(tmp_path, output_limit_bytes=3).run(
            ["true"], workspace
        )

    assert result.stdout == "123\n[output truncated]"
    assert result.stderr == "abc\n[output truncated]"


def test_timeout_force_removes_container_and_reports_timeout(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    process = FakeProcess()
    process.wait = Mock(side_effect=[subprocess.TimeoutExpired("docker", 1), -9])  # type: ignore[method-assign]
    with (
        patch("foundry_orchestrator.sandbox.subprocess.Popen", return_value=process),
        patch("foundry_orchestrator.sandbox.subprocess.run") as docker_rm,
    ):
        result = SandboxExecutor(tmp_path).run(
            ["sleep", "100"], workspace, timeout_seconds=1
        )

    rm_args = docker_rm.call_args.args[0]
    assert rm_args[:3] == ["docker", "rm", "--force"]
    assert result.timed_out
    assert result.exit_code == -9


@pytest.mark.parametrize("command", [[], [""], ["python", ""]])
def test_rejects_empty_command(command: list[str], tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    executor = SandboxExecutor(tmp_path)

    with pytest.raises(ValueError, match="command"):
        executor.run(command, workspace)


def test_rejects_workspace_outside_approved_root(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    outside = tmp_path / "outside"
    approved.mkdir()
    outside.mkdir()

    with pytest.raises(ValueError, match="inside approved_root"):
        SandboxExecutor(approved).run(["true"], outside)


def test_rejects_nonpositive_timeout_and_output_limit(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    executor = SandboxExecutor(tmp_path)

    with pytest.raises(ValueError, match="timeout_seconds"):
        executor.run(["true"], workspace, timeout_seconds=0)
    with pytest.raises(ValueError, match="output_limit_bytes"):
        SandboxExecutor(tmp_path, output_limit_bytes=0)
