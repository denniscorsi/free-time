"""The dashboard: one page, rewritten after every session, that shows where things stand.

It is written as README.md at the top of the archive repo, so GitHub shows it the moment
the repo is opened, on the web or in the phone app. No server, no login beyond GitHub's.

It is built only from the keeper's own records and the safe copy of the resident's folder
that already sits in the archive. The resident cannot read it.

Anything the resident wrote is shown as plain text: every character that means something
in Markdown is escaped, so its words can't turn into links, pictures or page structure.
Its picture files are shown as pictures.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

MAX_REQUEST_CHARS = 4000
MAX_FILES = 40
MAX_SESSIONS = 10
MAX_PICTURES = 6
MAX_WRITINGS = 5
EXCERPT_LINES = 16
EXCERPT_CHARS = 900
MAX_TEXT_BYTES = 300_000

PICTURES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
WRITINGS = {".md", ".txt", ".text", ""}
NOT_ITS_WORK = {"requests.md", "replies.md", "_NOT_COPIED.md"}

_SPECIAL = re.compile(r"([\\`*_{}\[\]()<>#+\-.!|~&=])")


def _when(iso: str | None, tz: ZoneInfo) -> str:
    if not iso:
        return "unknown"
    return _stamp(datetime.fromisoformat(iso), tz)


def _stamp(dt: datetime, tz: ZoneInfo) -> str:
    local = dt.astimezone(tz)
    return f"{local:%a %b} {local.day}, {local:%H:%M}"


def _bar(fraction: float, width: int = 20) -> str:
    filled = max(0, min(width, round(fraction * width)))
    return "█" * filled + "░" * (width - filled)


def _inert(line: str) -> str:
    """One line of the resident's text, made safe to drop into Markdown."""
    line = line.expandtabs(4).rstrip()
    body = line.lstrip(" ")
    return "&nbsp;" * (len(line) - len(body)) + _SPECIAL.sub(r"\\\1", body)


def _quote(text: str) -> str:
    """The resident's text as a quote block, line breaks kept."""
    lines = text.splitlines()
    out = []
    for i, line in enumerate(lines):
        if not line.strip():
            out.append(">")
            continue
        more = i + 1 < len(lines) and lines[i + 1].strip()
        out.append(f"> {_inert(line)}" + ("\\" if more else ""))
    return "\n".join(out)


def _size(n: int) -> str:
    return f"{n} B" if n < 1024 else (f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB")


def _link(archive: Path, path: Path) -> str:
    return quote(path.relative_to(archive).as_posix())


def _name(archive: Path, path: Path) -> str:
    return _inert(path.relative_to(archive / "home").as_posix())


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_TEXT_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\0" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _session_lines(archive: Path) -> list[str]:
    timeline = archive / "logs" / "timeline.md"
    if not timeline.is_file():
        return []
    lines = [line[2:] for line in timeline.read_text().splitlines() if line.startswith("- ")]
    out = []
    for line in reversed(lines[-MAX_SESSIONS:]):
        if line.startswith("Session ") and ":" in line:
            number = line[len("Session "):line.index(":")]
            if number.isdigit():
                line = f"[Session {number}](logs/session-{int(number):04d}.md){line[line.index(':'):]}"
        out.append(f"- {line}")
    return out


def _its_files(archive: Path) -> list[Path]:
    """Every file in the copy of its folder, newest first."""
    home = archive / "home"
    if not home.is_dir():
        return []
    found = [p for p in home.rglob("*") if p.is_file() and not p.is_symlink() and p.name != "_NOT_COPIED.md"]
    found.sort(key=lambda p: (p.stat().st_mtime, p.as_posix()), reverse=True)
    return found


def _made(archive: Path, files: list[Path], tz: ZoneInfo) -> list[str]:
    """Its newest pictures and writing, shown right on the page."""
    home = archive / "home"
    out: list[str] = []
    pictures = writings = 0
    for p in files:
        rel = p.relative_to(home)
        if any(part.startswith(".") for part in rel.parts) or (len(rel.parts) == 1 and p.name in NOT_ITS_WORK):
            continue
        ext = p.suffix.lower()
        made = _stamp(datetime.fromtimestamp(p.stat().st_mtime, tz), tz)
        head = f"**[{_name(archive, p)}]({_link(archive, p)})** · {made} · {_size(p.stat().st_size)}"
        if ext in PICTURES and pictures < MAX_PICTURES:
            pictures += 1
            out += [head, "", f"![{_name(archive, p)}]({_link(archive, p)})", ""]
        elif ext in WRITINGS and writings < MAX_WRITINGS:
            text = _read_text(p)
            if text is None or not text.strip():
                continue
            writings += 1
            lines = text.strip("\n").splitlines()
            shown = "\n".join(lines[:EXCERPT_LINES])[:EXCERPT_CHARS]
            out += [head, "", _quote(shown), ""]
            if len(lines) > EXCERPT_LINES or len(shown) < len("\n".join(lines[:EXCERPT_LINES])):
                out += [f"[Read the rest]({_link(archive, p)})", ""]
    return out


def render(status: dict, archive: Path, tz: ZoneInfo, daily: float, cap: float) -> str:
    ended = status.get("state") == "ended"
    s: list[str] = ["# Where things stand", ""]

    if ended:
        info = status.get("ended") or {}
        s.append(f"**The run is over.** It ended {_when(info.get('at'), tz)} ({info.get('reason')}).")
    else:
        s.append(f"**Asleep.** It wakes {_when(status.get('next_wake'), tz)}.")
    s.append("")
    left = float(status.get("energy_left_today_usd", 0.0))
    spent = float(status.get("total_spent_usd", 0.0))
    s.append("| | |")
    s.append("| --- | --- |")
    if not ended:
        shown = max(left, 0.0)
        note = "" if left >= 0 else f" (${-left:.2f} borrowed from tomorrow)"
        s.append(f"| Energy today | `{_bar(shown / daily if daily else 0)}` ${shown:.2f} of ${daily:.2f} left{note} |")
    s.append(f"| Spent so far | `{_bar(spent / cap if cap else 0)}` ${spent:.2f} of ${cap:.2f} |")
    s.append(f"| Day | {status.get('energy_day')} |")
    s.append(f"| Sessions | {status.get('sessions')} |")
    s.append(f"| Born | {_when(status.get('born'), tz)} |")
    if not ended and status.get("ends"):
        s.append(f"| Ends | {_when(status.get('ends'), tz)} (it can't see this) |")
    s.append(f"| Updated | {_when(status.get('updated'), tz)} |")
    s.append("")
    s.append("This page is rewritten each time a session ends.")
    s.append("")

    # ---- requests ----
    s.append("## Its requests")
    s.append("")
    requests = archive / "home" / "requests.md"
    text = (_read_text(requests) or "").strip() if requests.is_file() and not requests.is_symlink() else ""
    changed = status.get("requests_changed_session")
    replied = status.get("replies_delivered_session") or 0
    if not text:
        s.append("Nothing yet. It hasn't written a requests.md.")
    else:
        if status.get("reply_waiting"):
            s.append("**Your reply is waiting.** It will find it at its next wake-up.")
        elif changed and changed >= replied:
            s.append(f"**New since your last reply** (changed in session {changed}).")
        else:
            s.append(f"No change since your last reply (last changed in session {changed}).")
        s.append("")
        s.append(_quote(text[:MAX_REQUEST_CHARS]))
        if len(text) > MAX_REQUEST_CHARS:
            s.append("")
            s.append("[The rest is in home/requests.md](home/requests.md)")
    s.append("")
    s.append("To answer, edit [from-human/replies.md](from-human/replies.md). It replaces the old reply, "
             "so write the whole file each time. Log your reasoning in [from-human/decisions.md](from-human/decisions.md).")
    s.append("")

    # ---- what it has made ----
    files = _its_files(archive)
    s.append("## What it has made, newest first")
    s.append("")
    s.extend(_made(archive, files, tz) or ["No pictures or writing yet.", ""])

    # ---- sessions ----
    s.append("## Latest sessions")
    s.append("")
    s.extend(_session_lines(archive) or ["No sessions yet."])
    s.append("")
    s.append("Full list: [logs/timeline.md](logs/timeline.md). Each session link opens a readable transcript.")
    s.append("")

    # ---- its folder ----
    s.append("## Everything in its folder")
    s.append("")
    for p in files[:MAX_FILES]:
        made = _stamp(datetime.fromtimestamp(p.stat().st_mtime, tz), tz)
        s.append(f"- [{_name(archive, p)}]({_link(archive, p)}) · {made} · {_size(p.stat().st_size)}")
    if len(files) > MAX_FILES:
        s.append(f"- and {len(files) - MAX_FILES} more in [home/](home)")
    if not files:
        s.append("Empty.")
    s.append("")
    return "\n".join(s)


def write(status: dict, archive: Path, tz: ZoneInfo, daily: float, cap: float) -> None:
    (archive / "README.md").write_text(render(status, archive, tz, daily, cap))
