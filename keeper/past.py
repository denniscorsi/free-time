"""The resident's record of its own past.

The model starts every session with no memory of the last one. So that its past
does not depend on what it chose to write down, the keeper saves a record of every
session by itself: what the resident was shown when it woke, what it thought (the
API's summary of its reasoning), what it said, each thing it did, and what came back.

  past/session-0001.md   one file per session
  past/index.md          one line per session

On the server this folder is mounted into the container read-only, so the resident
can read its past but not rewrite it. At each wake-up the keeper adds the list of
earlier sessions to the wake message. Reading a session's file costs the resident
energy like any other reading, which is the only cost of remembering.

The record is mechanical. No model writes or summarises it, and it holds nothing the
resident did not already see in the session itself.
"""

from __future__ import annotations

import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

RECAP_LIMIT = 60  # sessions listed in a wake message; older ones stay in index.md

ENDINGS = {
    "sleep": "Went to sleep",
    "stopped": "Stopped without setting a wake time",
    "exhausted": "Ran out of energy and fell asleep",
    "refusal": "Stopped by an automatic safety filter on the model",
    "cut_off": "Cut short by a technical fault",
    "api_error": "Cut short by a technical fault",
}


class Tally:
    """Counts what the resident did in a session, for the one-line summary."""

    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()
        self.written: list[str] = []

    def see(self, blocks: list[dict]) -> None:
        for b in blocks:
            kind, name = b.get("type"), b.get("name")
            if kind == "tool_use":
                if name == "shell":
                    self.counts["command"] += 1
                elif name == "read_file":
                    self.counts["file read"] += 1
                elif name == "write_file":
                    path = str((b.get("input") or {}).get("path", "")).strip()
                    if path and path not in self.written:
                        self.written.append(path)
            elif kind == "server_tool_use":
                if name == "web_search":
                    self.counts["search"] += 1
                elif name == "web_fetch":
                    self.counts["page opened"] += 1

    def summary(self) -> str:
        parts = []
        for label, plural in (("command", "commands"), ("search", "searches"), ("page opened", "pages opened"),
                              ("file read", "files read")):
            n = self.counts[label]
            if n:
                parts.append(f"{n} {label if n == 1 else plural}")
        if self.written:
            shown = ", ".join(self.written[:5]) + (f" and {len(self.written) - 5} more" if len(self.written) > 5 else "")
            parts.append(f"wrote {shown}")
        return ", ".join(parts) if parts else "no actions"


class Past:
    def __init__(self, host_dir: Path, shown: str, tz: ZoneInfo):
        self.dir = Path(host_dir)
        self.shown = shown.rstrip("/")  # the path the resident sees it at
        self.tz = tz
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o755)

    def _append(self, path: Path, text: str) -> None:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o644)  # the resident's user must be able to read it

    def write(self, session: int, text: str) -> None:
        """Add to a session's record."""
        if text.strip():
            self._append(self.dir / f"session-{session:04d}.md", text.rstrip() + "\n\n")

    def index(self, line: str) -> None:
        path = self.dir / "index.md"
        if not path.exists():
            self._append(path, "# Your sessions\n\nOne line per session. Each session's record is in this folder.\n\n")
        self._append(path, f"- {line}\n")

    def close(self, session: int, started: datetime, ended: datetime, did: str, how: str, wake: datetime | None) -> None:
        """One line in the index for a finished session."""
        s, e = started.astimezone(self.tz), ended.astimezone(self.tz)
        ending = ENDINGS.get(how, "Ended")
        if wake is not None and how in ("sleep", "stopped", "exhausted"):
            w = wake.astimezone(self.tz)
            ending += f" until {w:%a %b} {w.day}, {w:%H:%M}"
        self.index(f"Session {session}: {s:%a %b} {s.day}, {s:%H:%M} to {e:%H:%M}. {did[0].upper()}{did[1:]}. {ending}.")

    def lines(self) -> list[str]:
        path = self.dir / "index.md"
        if not path.exists():
            return []
        return [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("- ")]

    def recap(self) -> str:
        """The list of earlier sessions added to a wake message. Empty before the first session ends."""
        lines = self.lines()
        if not lines:
            return ""
        out = [f"Your earlier sessions (each one's record is in {self.shown}):"]
        if len(lines) > RECAP_LIMIT:
            out.append(f"({len(lines) - RECAP_LIMIT} older sessions are listed in {self.shown}/index.md)")
        out.extend(lines[-RECAP_LIMIT:])
        return "\n".join(out)
