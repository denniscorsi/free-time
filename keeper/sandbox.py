"""Where the resident's commands run.

On the server this is a Docker container with no network. Everything the keeper
does inside the resident's folder goes through the container, as the resident's
own user, so a symlink or odd file in that folder can never make the keeper
touch anything on the host.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ExecResult:
    output: str
    exit_code: int
    timed_out: bool = False


def clip(text: str, limit: int) -> str:
    """Keep the head and tail of long output."""
    if len(text) <= limit:
        return text
    half = limit // 2
    dropped = len(text) - 2 * half
    return f"{text[:half]}\n[... {dropped} characters left out ...]\n{text[-half:]}"


def _run(argv: list[str], timeout: int, stdin: str | None = None, cwd: str | None = None) -> ExecResult:
    try:
        proc = subprocess.run(
            argv,
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout + 15,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout if isinstance(exc.stdout, str) else ""
        return ExecResult(output=partial or "", exit_code=124, timed_out=True)
    except FileNotFoundError as exc:
        return ExecResult(output=f"keeper error: {exc}", exit_code=127)
    out = proc.stdout
    if proc.stderr:
        joiner = "" if (not out or out.endswith("\n")) else "\n"
        out = f"{out}{joiner}{proc.stderr}"
    # `timeout` exits 124 when it had to stop the command (137 if it had to kill it).
    return ExecResult(output=out, exit_code=proc.returncode, timed_out=proc.returncode in (124, 137))


_WRITE_SCRIPT = 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"'


class Sandbox:
    home: str

    def run(self, command: str, timeout: int) -> ExecResult:  # pragma: no cover - interface
        raise NotImplementedError

    def read_file(self, path: str, max_bytes: int) -> ExecResult:  # pragma: no cover
        raise NotImplementedError

    def write_file(self, path: str, content: str) -> ExecResult:  # pragma: no cover
        raise NotImplementedError

    def ensure_home(self) -> None:  # pragma: no cover
        raise NotImplementedError

    def snapshot_argv(self) -> list[str]:  # pragma: no cover
        """A command that writes a tar of the resident's folder to stdout."""
        raise NotImplementedError


class DockerSandbox(Sandbox):
    def __init__(self, container: str, user: str, home: str):
        self.container = container
        self.user = user
        self.home = home

    def _exec(self, *args: str, interactive: bool = False, workdir: str | None = None) -> list[str]:
        argv = ["docker", "exec"]
        if interactive:
            argv.append("-i")
        return [*argv, "-u", self.user, "-w", workdir or self.home, self.container, *args]

    def run(self, command: str, timeout: int) -> ExecResult:
        argv = self._exec("timeout", "-k", "5", f"{timeout}s", "bash", "-lc", command)
        return _run(argv, timeout)

    def read_file(self, path: str, max_bytes: int) -> ExecResult:
        return _run(self._exec("head", "-c", str(max_bytes), "--", path), 30)

    def write_file(self, path: str, content: str) -> ExecResult:
        argv = self._exec("sh", "-c", _WRITE_SCRIPT, "sh", path, interactive=True)
        return _run(argv, 30, stdin=content)

    def ensure_home(self) -> None:
        _run(self._exec("mkdir", "-p", "--", self.home, workdir="/"), 30)

    def snapshot_argv(self) -> list[str]:
        # Absolute path to tar so nothing in the resident's folder can stand in for it.
        return self._exec("/usr/bin/tar", "-c", "--exclude=.git", "-f", "-", "-C", self.home, ".", workdir="/")


class LocalSandbox(Sandbox):
    """Runs commands directly in a folder on this machine. For tests only: no isolation."""

    def __init__(self, home: Path):
        self.home = str(home)
        Path(self.home).mkdir(parents=True, exist_ok=True)

    def _path(self, path: str) -> str:
        return path if os.path.isabs(path) else str(Path(self.home) / path)

    def run(self, command: str, timeout: int) -> ExecResult:
        return _run(["timeout", "-k", "5", f"{timeout}s", "bash", "-c", command], timeout, cwd=self.home)

    def read_file(self, path: str, max_bytes: int) -> ExecResult:
        return _run(["head", "-c", str(max_bytes), "--", self._path(path)], 30, cwd=self.home)

    def write_file(self, path: str, content: str) -> ExecResult:
        return _run(["sh", "-c", _WRITE_SCRIPT, "sh", self._path(path)], 30, stdin=content, cwd=self.home)

    def ensure_home(self) -> None:
        Path(self.home).mkdir(parents=True, exist_ok=True)

    def snapshot_argv(self) -> list[str]:
        return ["tar", "-c", "--exclude=.git", "-f", "-", "-C", self.home, "."]


def make_sandbox(kind: str, container: str, user: str, container_home: str, local_home: Path) -> Sandbox:
    if kind == "docker":
        return DockerSandbox(container, user, container_home)
    if kind == "local":
        return LocalSandbox(local_home)
    raise ValueError(f"Unknown sandbox kind: {kind!r}")
