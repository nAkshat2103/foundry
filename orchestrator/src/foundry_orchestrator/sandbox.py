"""Run one command in a resource-limited Docker container."""

from __future__ import annotations

import subprocess
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import IO

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SandboxTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1, max_length=64)
    command: list[str] = Field(min_length=1)
    workspace: str = Field(min_length=1)
    timeout_seconds: int = Field(default=60, ge=1, le=300)

    @field_validator("command")
    @classmethod
    def validate_command(cls, command: list[str]) -> list[str]:
        if any(not part for part in command):
            raise ValueError("command arguments must be non-empty")
        return command

    @model_validator(mode="after")
    def validate_relative_workspace(self) -> SandboxTaskRequest:
        posix_path = PurePosixPath(self.workspace)
        windows_path = PureWindowsPath(self.workspace)
        if (
            not posix_path.parts
            or not windows_path.parts
            or posix_path.is_absolute()
            or windows_path.is_absolute()
            or windows_path.drive
            or ".." in posix_path.parts
            or ".." in windows_path.parts
        ):
            raise ValueError("workspace must be a relative path without traversal")
        if "\x00" in self.workspace:
            raise ValueError("workspace path cannot contain a null byte")
        return self


@dataclass(frozen=True)
class SandboxResult:
    """Bounded output and completion status for one container execution."""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool


class _BoundedReader(threading.Thread):
    def __init__(self, stream: IO[bytes], limit: int) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._limit = limit
        self.data = bytearray()
        self.truncated = False

    def run(self) -> None:
        while True:
            chunk = self._stream.read(8192)
            if not chunk:
                return
            room = self._limit - len(self.data)
            if room > 0:
                self.data.extend(chunk[:room])
            if len(chunk) > room:
                self.truncated = True

    def text(self) -> str:
        value = self.data.decode("utf-8", errors="replace")
        if self.truncated:
            value += "\n[output truncated]"
        return value


class SandboxExecutor:
    """Execute commands under an approved root using the local Docker daemon."""

    def __init__(
        self,
        approved_root: Path,
        *,
        image: str = "python:3.12-slim",
        output_limit_bytes: int = 64_000,
        docker_executable: str = "docker",
    ) -> None:
        if output_limit_bytes < 1:
            raise ValueError("output_limit_bytes must be positive")
        self.approved_root = approved_root.resolve(strict=True)
        if not self.approved_root.is_dir():
            raise ValueError("approved_root must be a directory")
        self.image = image
        self.output_limit_bytes = output_limit_bytes
        self.docker_executable = docker_executable

    def run(
        self,
        command: list[str],
        workspace: Path,
        *,
        timeout_seconds: float = 60,
    ) -> SandboxResult:
        if not command or any(not item for item in command):
            raise ValueError("command must contain non-empty arguments")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")

        workspace_path = workspace.resolve(strict=True)
        if not workspace_path.is_dir():
            raise ValueError("workspace must be a directory")
        try:
            workspace_path.relative_to(self.approved_root)
        except ValueError as error:
            raise ValueError("workspace must be inside approved_root") from error
        source = workspace_path.as_posix()
        if "," in source:
            raise ValueError("workspace path cannot contain a comma")

        container_name = f"foundry-task-{uuid.uuid4().hex}"
        docker_command = [
            self.docker_executable,
            "run",
            "--name",
            container_name,
            "--rm",
            "--network",
            "none",
            "--memory",
            "512m",
            "--cpus",
            "1",
            "--pids-limit",
            "64",
            "--read-only",
            "--security-opt",
            "no-new-privileges",
            "--cap-drop",
            "ALL",
            "--mount",
            f"type=bind,source={source},target=/workspace",
            "--workdir",
            "/workspace",
            self.image,
            *command,
        ]
        process = subprocess.Popen(
            docker_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert process.stdout is not None
        assert process.stderr is not None
        stdout_reader = _BoundedReader(process.stdout, self.output_limit_bytes)
        stderr_reader = _BoundedReader(process.stderr, self.output_limit_bytes)
        stdout_reader.start()
        stderr_reader.start()
        timed_out = False
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            subprocess.run(
                [self.docker_executable, "rm", "--force", container_name],
                capture_output=True,
                timeout=10,
                check=False,
            )
            process.kill()
            process.wait()
        stdout_reader.join()
        stderr_reader.join()
        return SandboxResult(
            exit_code=process.returncode if process.returncode is not None else -1,
            stdout=stdout_reader.text(),
            stderr=stderr_reader.text(),
            timed_out=timed_out,
        )
