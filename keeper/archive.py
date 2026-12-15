"""The archive: logs plus a snapshot of the resident's folder, pushed to a private git repo.

Layout of the archive folder (which is a clone of the private repo):

  logs/           everything the keeper logged
  home/           a copy of the resident's folder as of the last session
  README.md       the dashboard: status, its requests, what it has made, latest sessions (GitHub shows it first)
  status.json     the same status as data, including the end time (the resident cannot read the archive)
  from-human/    the one place a person writes: replies.md and decisions.md

The snapshot is taken by running tar inside the container and unpacking it here
with strict checks, so nothing in the resident's folder can point the keeper at
host files. Only regular files are copied; links and special files are listed
in home/_NOT_COPIED.md.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path

from zoneinfo import ZoneInfo

from . import dashboard
from .config import Config
from .logs import RunLog
from .sandbox import Sandbox

_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0"}
_GIT_ID = ["-c", "user.name=keeper", "-c", "user.email=keeper@localhost"]


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def snapshot_home(sandbox: Sandbox, dest: Path, max_file_bytes: int, max_total_bytes: int) -> list[str]:
    """Copy the resident's folder into `dest`. Returns notes about anything left out."""
    tmp = dest.with_name(dest.name + ".incoming")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    left_out: list[str] = []
    total = 0
    proc = subprocess.Popen(sandbox.snapshot_argv(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL)
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for member in tar:
                name = member.name
                if member.isdir():
                    try:
                        tar.extract(member, tmp, filter="data")
                    except (tarfile.TarError, OSError) as exc:
                        left_out.append(f"{name}: {exc}")
                    continue
                if not member.isreg():
                    left_out.append(f"{name}: not a regular file (link or special file)")
                    continue
                if member.size > max_file_bytes:
                    left_out.append(f"{name}: too large ({member.size / 1e6:.1f} MB)")
                    continue
                if total + member.size > max_total_bytes:
                    left_out.append(f"{name}: snapshot size limit reached")
                    continue
                try:
                    tar.extract(member, tmp, filter="data")
                    total += member.size
                except (tarfile.TarError, OSError) as exc:
                    left_out.append(f"{name}: {exc}")
    except tarfile.TarError as exc:
        left_out.append(f"snapshot incomplete: {exc}")
    finally:
        if proc.stdout:
            proc.stdout.close()
        try:
            proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
    if left_out:
        (tmp / "_NOT_COPIED.md").write_text(
            "# Not copied into the archive\n\n" + "\n".join(f"- {line}" for line in left_out) + "\n"
        )
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    return left_out


class Archive:
    def __init__(self, cfg: Config, sandbox: Sandbox, log: RunLog):
        self.cfg = cfg
        self.sandbox = sandbox
        self.log = log
        self.dir = cfg.archive_dir

    @property
    def is_repo(self) -> bool:
        return (self.dir / ".git").exists()

    def _git(self, *args: str, timeout: int = 180) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *_GIT_ID, *args], cwd=self.dir, capture_output=True, text=True, timeout=timeout,
            env={**os.environ, **_GIT_ENV},
        )

    def _has_remote(self) -> bool:
        return bool(self._git("remote").stdout.strip())

    def _has_upstream(self) -> bool:
        """False until the first push, e.g. when the GitHub repo is still empty."""
        return self._git("rev-parse", "-q", "--verify", "@{u}").returncode == 0

    def pull(self, now: datetime) -> None:
        if not self.is_repo or not self._has_remote():
            return
        try:
            self._git("fetch", "-q")
            if not self._has_upstream():
                return
            res = self._git("pull", "--rebase", "--autostash", "-q")
            if res.returncode != 0:
                self._git("rebase", "--abort")
                self.log.keeper(now, f"archive pull failed: {res.stderr.strip()[:300]}")
        except (subprocess.TimeoutExpired, OSError) as exc:
            self.log.keeper(now, f"archive pull failed: {exc}")

    def replies(self) -> str | None:
        path = self.dir / "from-human" / "replies.md"
        try:
            return path.read_text() if path.is_file() and not path.is_symlink() else None
        except OSError:
            return None

    def publish(self, now: datetime, status: dict, message: str) -> None:
        """Refresh the archive folder and, if it is a git repo with a remote, commit and push."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            shutil.copytree(self.cfg.log_dir, self.dir / "logs", dirs_exist_ok=True)
            snapshot_home(
                self.sandbox, self.dir / "home",
                int(self.cfg.archive_max_file_mb * 1e6), int(self.cfg.archive_max_total_mb * 1e6),
            )
            (self.dir / "from-human").mkdir(exist_ok=True)
            reply = self.replies()
            status = {**status, "reply_waiting": bool(
                reply is not None and reply.strip() and status.get("delivered_reply_hash") is not None
                and text_hash(reply) != status.get("delivered_reply_hash"))}
            status.pop("delivered_reply_hash", None)
            (self.dir / "status.json").write_text(json.dumps(status, indent=2) + "\n")
            dashboard.write(status, self.dir, ZoneInfo(self.cfg.timezone), self.cfg.daily_energy_usd,
                            self.cfg.total_cap_usd)
            if not self.is_repo:
                return
            # -f so a .gitignore the resident writes in its own folder can't hide files from the archive.
            self._git("add", "-A", "-f")
            if self._git("status", "--porcelain").stdout.strip():
                res = self._git("commit", "-q", "-m", message)
                if res.returncode != 0:
                    self.log.keeper(now, f"archive commit failed: {res.stderr.strip()[:300]}")
                    return
            if self._has_remote():
                self.pull(now)
                res = self._git("push", "-q", "-u", "origin", "HEAD")
                if res.returncode != 0:
                    self.log.keeper(now, f"archive push failed: {res.stderr.strip()[:300]}")
        except (subprocess.TimeoutExpired, OSError, shutil.Error) as exc:
            # The archive is a convenience. A failure here must never stop the run.
            self.log.keeper(now, f"archive publish failed: {exc}")
