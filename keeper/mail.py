"""Notes between two residents on the same server. Off unless `mail_peer_home` is set.

Each resident has two folders inside its own folder: `mail/outbox` and `mail/inbox`.
Whatever one resident leaves in its outbox, the other's keeper copies into that other
resident's inbox. Nothing else passes between them.

It works like a phone. A note is picked up the moment the receiving resident is awake:
at its wake-up, and between its actions while it is awake. If it is asleep, the note waits.
A note never wakes anyone.

Each keeper only reads the other resident's outbox and only writes into its own resident's
inbox, so the two keepers never write to the same place. The sender's note stays in its
outbox, as a sent note would.

A resident's outbox is written by a model, so it is read with the same suspicion as the
rest of its folder: plain files only, no links, short plain names, a size limit.

`mail_open_boxes` decides whether a resident has the two folders from the start. With it
off, the resident has no mail folder at all until the first note arrives; then it gets an
inbox with the note in it and an empty outbox beside it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config
from .sandbox import Sandbox

SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}$")
MAX_NOTES_PER_CHECK = 20


class Mail:
    def __init__(self, cfg: Config, sandbox: Sandbox, tz: ZoneInfo):
        self.cfg = cfg
        self.sandbox = sandbox
        self.tz = tz
        self.dir = cfg.mail_dir
        self.peer_home = Path(cfg.mail_peer_home) if cfg.mail_peer_home else None
        self.state = cfg.state_dir / "mail.json"

    @property
    def enabled(self) -> bool:
        return self.peer_home is not None

    def open_boxes(self) -> bool:
        """Make sure this resident has an inbox and an outbox. Safe to call at every wake-up."""
        res = self.sandbox.run(f"mkdir -p -- '{self.dir}/inbox' '{self.dir}/outbox'", 20)
        return res.exit_code == 0

    def collect(self, now: datetime) -> list[str]:
        """Copy any new notes from the other resident's outbox into this resident's inbox.

        Returns the paths of the notes just delivered, as the resident would type them.
        """
        if not self.enabled:
            return []
        seen = self._seen()
        delivered: list[str] = []
        for name, text, digest in self._waiting(now, seen):
            if not delivered and not self.open_boxes():
                break
            local = now.astimezone(self.tz)
            path = f"{self.dir}/inbox/{local:%m%d-%H%M%S}-{name}"
            if self.sandbox.write_file(path, text).exit_code != 0:
                continue
            seen[name] = digest
            delivered.append(path)
        if delivered:
            self.state.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state.with_suffix(".tmp")
            tmp.write_text(json.dumps(seen, indent=1, sort_keys=True))
            tmp.replace(self.state)
        return delivered

    @staticmethod
    def announce(paths: list[str]) -> str:
        """The one line a resident is shown when notes arrive. It names the files and nothing else."""
        return "New in your folder: " + ", ".join(paths) + "."

    # ---- reading the other resident's outbox ----

    def _seen(self) -> dict[str, str]:
        try:
            data = json.loads(self.state.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _open_peer_outbox(self) -> int | None:
        """Open the other resident's outbox, refusing a link anywhere on the way down.

        Everything below the other resident's folder is written by a model. If `mail` or `outbox`
        were a link to somewhere else on this server, following it would hand that place's files
        to the first resident. So each step is opened as a real directory or not at all.
        """
        try:
            fd = os.open(self.peer_home, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            return None
        for part in (*Path(self.dir).parts, "outbox"):
            try:
                step = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError:
                return None
            finally:
                os.close(fd)
            fd = step
        return fd

    def _waiting(self, now: datetime, seen: dict[str, str]):
        outbox = self._open_peer_outbox()
        if outbox is None:
            return
        try:
            with os.scandir(outbox) as listing:
                names = sorted(entry.name for entry in listing)
            found = 0
            for name in names:
                if found >= MAX_NOTES_PER_CHECK:
                    break
                if not SAFE_NAME.match(name):
                    continue
                data = _read_plain_file(outbox, name, self.cfg.mail_max_bytes, now, self.cfg.mail_settle_s)
                if data is None:
                    continue
                digest = hashlib.sha256(data).hexdigest()
                if seen.get(name) == digest:
                    continue
                found += 1
                yield name, data.decode("utf-8", errors="replace"), digest
        except OSError:
            return
        finally:
            os.close(outbox)


def _read_plain_file(folder: int, name: str, limit: int, now: datetime, settle_s: float) -> bytes | None:
    """Read one regular file in an already opened folder, never through a link."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=folder)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        # A note still being written is left for the next check. A note dated in the future
        # (a clock oddity, or a resident setting the date by hand) is not held back.
        if 0 <= now.timestamp() - info.st_mtime < settle_s:
            return None
        data = os.read(fd, limit + 1)
        return None if len(data) > limit else data
    except OSError:
        return None
    finally:
        os.close(fd)
