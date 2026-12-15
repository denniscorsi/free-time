"""The resident's tools: what it is offered, and how its own tools are carried out.

Client tools (shell, read_file, write_file, sleep) run here, inside the sandbox.
Server tools (web_search, web_fetch) run at Anthropic and can only read the web.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .config import Config
from .sandbox import Sandbox, clip

MAX_READ_BYTES = 200_000


def blocked_list(entries: list[str], tool: str, paths_allowed: bool) -> list[str]:
    """Check a block list against the API's domain-filtering rules. A bad entry would be rejected by
    the API, or worse, silently never match, so the keeper refuses to start with one."""
    for entry in entries:
        domain = entry.split("/", 1)[0]
        if not isinstance(entry, str) or not entry or not entry.isascii() or "://" in entry or " " in entry:
            raise ValueError(f"{tool}: {entry!r} must be a plain ASCII domain with no scheme, like example.com")
        if "*" in domain or "." not in domain:
            raise ValueError(f"{tool}: {entry!r} needs a full domain with no wildcard in it")
        if "/" in entry and not paths_allowed:
            raise ValueError(f"{tool}: {entry!r} has a path, and page-reading can only be blocked by whole domain")
    return list(entries)


def tool_definitions(cfg: Config) -> list[dict]:
    tools: list[dict] = [
        {
            "name": "shell",
            "description": (
                "Run a bash command on your machine. The working directory is your folder. "
                f"Returns the output and exit code. A command is stopped after {cfg.command_timeout_s} seconds."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
        {
            "name": "read_file",
            "description": "Read a file on your machine. Relative paths start from your folder.",
            "input_schema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
        {
            "name": "write_file",
            "description": (
                "Create or overwrite a file on your machine with the given content. "
                "Relative paths start from your folder."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
        {
            "name": "sleep",
            "description": (
                "End this session and go to sleep. To choose when you wake, give wake_in_minutes, "
                "or wake_at as YYYY-MM-DD HH:MM in local time. With neither, you wake when your energy next resets."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "wake_in_minutes": {"type": "integer", "minimum": 1},
                    "wake_at": {"type": "string"},
                },
            },
        },
    ]
    if cfg.web_search:
        # Basic version: results go straight into context, no code execution involved.
        search: dict = {"type": "web_search_20250305", "name": "web_search"}
        if cfg.web_search_blocked:
            search["blocked_domains"] = blocked_list(cfg.web_search_blocked, "web_search_blocked", True)
        tools.append(search)
    if cfg.web_fetch:
        fetch: dict = (
            {
                "type": "web_fetch_20250910",
                "name": "web_fetch",
                "max_content_tokens": cfg.web_fetch_max_content_tokens,
                # Only URLs that came from the web itself (search results, pages already
                # opened) can be fetched. A URL the resident typed into a file or printed
                # from a command cannot. This stops it from sending data out by building
                # its own URLs, which keeps "can't publish anything online" true.
                "url_sources": {"client_tool_results": {"type": "none"}},
            }
        )
        if cfg.web_fetch_blocked:
            fetch["blocked_domains"] = blocked_list(cfg.web_fetch_blocked, "web_fetch_blocked", False)
        tools.append(fetch)
    return tools


class BadWakeTime(ValueError):
    pass


def parse_wake(tool_input: dict, now: datetime, tz: ZoneInfo, default: datetime) -> datetime:
    """Turn the sleep tool's input into a wake time. Raises BadWakeTime with a message for the resident."""
    minutes = tool_input.get("wake_in_minutes")
    at = tool_input.get("wake_at")
    if minutes is not None and at:
        raise BadWakeTime("Give wake_in_minutes or wake_at, not both.")
    if minutes is not None:
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            raise BadWakeTime("wake_in_minutes must be a whole number.") from None
        if minutes < 1:
            raise BadWakeTime("wake_in_minutes must be at least 1.")
        try:
            return now + timedelta(minutes=minutes)
        except OverflowError:
            raise BadWakeTime("wake_in_minutes is too large.") from None
    if at:
        text = str(at).strip().replace("T", " ")
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                wake = datetime.strptime(text, fmt).replace(tzinfo=tz)
                break
            except ValueError:
                continue
        else:
            raise BadWakeTime("wake_at must look like 2026-12-20 09:30 (local time).")
        return max(wake, now + timedelta(minutes=1))
    return default


@dataclass
class ToolOutcome:
    text: str
    is_error: bool = False


def run_client_tool(name: str, tool_input: dict, sandbox: Sandbox, cfg: Config) -> ToolOutcome:
    """Carry out shell, read_file or write_file. (sleep is handled by the session loop.)"""
    limit = cfg.max_tool_output_chars
    if not isinstance(tool_input, dict):
        return ToolOutcome("The tool input was not understood.", is_error=True)

    if name == "shell":
        command = tool_input.get("command")
        if not isinstance(command, str) or not command.strip():
            return ToolOutcome("No command was given.", is_error=True)
        res = sandbox.run(command, cfg.command_timeout_s)
        text = clip(res.output, limit)
        if res.timed_out:
            text += f"\n[stopped after {cfg.command_timeout_s} seconds]"
        elif res.exit_code != 0:
            text += f"\n[exit code {res.exit_code}]"
        return ToolOutcome(text or "[no output]")

    if name == "read_file":
        path = tool_input.get("path")
        if not isinstance(path, str) or not path:
            return ToolOutcome("No path was given.", is_error=True)
        res = sandbox.read_file(path, MAX_READ_BYTES)
        if res.exit_code != 0:
            return ToolOutcome(clip(res.output, limit) or "Could not read that file.", is_error=True)
        return ToolOutcome(clip(res.output, limit) or "[empty file]")

    if name == "write_file":
        path = tool_input.get("path")
        content = tool_input.get("content")
        if not isinstance(path, str) or not path:
            return ToolOutcome("No path was given.", is_error=True)
        if not isinstance(content, str):
            return ToolOutcome("No content was given.", is_error=True)
        res = sandbox.write_file(path, content)
        if res.exit_code != 0:
            return ToolOutcome(clip(res.output, limit) or "Could not write that file.", is_error=True)
        return ToolOutcome(f"Wrote {len(content)} characters to {path}.")

    return ToolOutcome(f"There is no tool called {name}.", is_error=True)
