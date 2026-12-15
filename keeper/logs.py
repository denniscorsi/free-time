"""Logs: a full machine-readable record, and a transcript a person can read on a phone.

logs/session-0001.jsonl   every event of the session, in order
logs/session-0001.md      the same session as a readable transcript
logs/timeline.md          one line per session
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_OPAQUE_KEYS = {"encrypted_content", "encrypted_index", "signature", "data"}
_OPAQUE_LIMIT = 400


def scrub(obj: Any) -> Any:
    """Drop long opaque blobs (encrypted search content, signatures, base64 PDFs) from a log copy."""
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if key in _OPAQUE_KEYS and isinstance(value, str) and len(value) > _OPAQUE_LIMIT:
                out[key] = f"[{len(value)} characters not logged]"
            else:
                out[key] = scrub(value)
        return out
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    return obj


def dump_blocks(content: Any) -> list[dict]:
    blocks = []
    for block in content or []:
        if hasattr(block, "model_dump"):
            blocks.append(block.model_dump(mode="json", exclude_none=True))
        elif isinstance(block, dict):
            blocks.append(block)
        else:
            blocks.append({"type": "unknown", "repr": repr(block)})
    return blocks


IN_LOG = "in the .jsonl log"
NOT_KEPT = "not kept in this record"


def _short(text: str, limit: int, more: str = IN_LOG) -> str:
    text = text.rstrip()
    return text if len(text) <= limit else f"{text[:limit]}\n[... {len(text) - limit} more characters {more}]"


def _fence(text: str) -> str:
    fence = "````" if "```" in text else "```"
    return f"{fence}\n{text}\n{fence}"


def render_blocks(blocks: list[dict], more: str = IN_LOG) -> str:
    """Markdown for one assistant response."""
    parts: list[str] = []
    for b in blocks:
        kind = b.get("type")
        if kind == "thinking":
            thought = (b.get("thinking") or "").strip()
            if thought:
                quoted = "\n".join(f"> {line}" for line in _short(thought, 4000, more).splitlines())
                parts.append(f"*Thinking (summary):*\n\n{quoted}")
        elif kind == "redacted_thinking":
            parts.append("*Thinking (redacted by the API).*")
        elif kind == "text":
            text = (b.get("text") or "").strip()
            if text:
                parts.append(text)
        elif kind == "tool_use":
            name = b.get("name")
            inp = b.get("input") or {}
            if name == "shell":
                parts.append(f"**shell**\n\n{_fence(str(inp.get('command', '')))}")
            elif name == "write_file":
                body = _short(str(inp.get("content", "")), 3000, more)
                parts.append(f"**write_file** `{inp.get('path')}`\n\n{_fence(body)}")
            elif name == "read_file":
                parts.append(f"**read_file** `{inp.get('path')}`")
            elif name == "sleep":
                parts.append(f"**sleep** `{json.dumps(inp)}`")
            else:
                parts.append(f"**{name}** `{json.dumps(inp)[:500]}`")
        elif kind == "server_tool_use":
            inp = b.get("input") or {}
            target = inp.get("query") or inp.get("url") or json.dumps(inp)[:300]
            parts.append(f"**{b.get('name')}**: {target}")
        elif kind == "web_search_tool_result":
            content = b.get("content")
            if isinstance(content, list):
                lines = [f"- [{r.get('title', '?')}]({r.get('url', '')})" for r in content[:10]]
                parts.append("Search results:\n\n" + "\n".join(lines) if lines else "Search results: none")
            else:
                parts.append(f"Search error: `{(content or {}).get('error_code')}`")
        elif kind == "web_fetch_tool_result":
            content = b.get("content") or {}
            if content.get("type") == "web_fetch_result":
                source = (content.get("content") or {}).get("source") or {}
                text = source.get("data", "") if source.get("type") == "text" else "[non-text document]"
                parts.append(f"Opened {content.get('url')}\n\n{_fence(_short(str(text), 800, more))}")
            else:
                parts.append(f"Could not open page: `{content.get('error_code')}`")
        else:
            parts.append(f"*({kind} block)*")
    return "\n\n".join(parts)


class RunLog:
    def __init__(self, log_dir: Path, tz: ZoneInfo):
        self.dir = Path(log_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.tz = tz

    def _stem(self, session: int) -> Path:
        return self.dir / f"session-{session:04d}"

    def event(self, session: int, now: datetime, kind: str, **data: Any) -> None:
        record = {"t": now.astimezone(self.tz).isoformat(timespec="seconds"), "kind": kind, **scrub(data)}
        with open(self._stem(session).with_suffix(".jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def md(self, session: int, text: str) -> None:
        with open(self._stem(session).with_suffix(".md"), "a", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\n\n")

    def timeline(self, line: str) -> None:
        path = self.dir / "timeline.md"
        if not path.exists():
            path.write_text("# Timeline\n\nOne line per session.\n\n")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"- {line}\n")

    def keeper(self, now: datetime, message: str) -> None:
        """Notes about the keeper itself (errors, restarts), not about the resident."""
        with open(self.dir / "keeper.log", "a", encoding="utf-8") as fh:
            fh.write(f"{now.astimezone(self.tz).isoformat(timespec='seconds')} {message}\n")
