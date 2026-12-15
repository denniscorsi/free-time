"""Shared test helpers: a scripted stand-in for the model that returns real SDK Message objects."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic.types as t
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from keeper.clock import FakeClock  # noqa: E402
from keeper.config import Config  # noqa: E402
from keeper.ledger import Ledger  # noqa: E402
from keeper.logs import RunLog  # noqa: E402
from keeper.sandbox import LocalSandbox  # noqa: E402
from keeper.session import Body  # noqa: E402
from keeper.tools import tool_definitions  # noqa: E402

BIRTH = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)  # 08:00 in New York
TZ = ZoneInfo("America/New_York")


def text(s: str) -> dict:
    return {"type": "text", "text": s}


def thinking(s: str, signature: str = "sig") -> dict:
    return {"type": "thinking", "thinking": s, "signature": signature}


def tool_use(id_: str, name: str, input_: dict) -> dict:
    return {"type": "tool_use", "id": id_, "name": name, "input": input_}


def msg(content, stop="end_turn", inp=1000, out=200, cache_read=0, cache_write=0, searches=0, stop_details=None):
    data = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-fable-5-2",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {
            "input_tokens": inp,
            "output_tokens": out,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_write,
            "server_tool_use": {"web_search_requests": searches, "web_fetch_requests": 0},
        },
    }
    if stop_details:
        data["stop_details"] = stop_details
    return t.Message.model_validate(data)


class FakeModel:
    """Returns scripted responses. `script` is a list of Messages/exceptions, or a function of the messages so far."""

    def __init__(self, script, clock: FakeClock | None = None, seconds_per_call: float = 20):
        self.script = script
        self.clock = clock
        self.seconds_per_call = seconds_per_call
        self.calls: list[dict] = []

    def create(self, system, tools, messages):
        self.calls.append({"system": system, "tools": tools, "messages": [dict(m) for m in messages]})
        if self.clock:
            self.clock.advance(self.seconds_per_call)
        item = self.script(messages) if callable(self.script) else self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def cfg(tmp_path):
    return Config(sandbox="local", base_dir=str(tmp_path / "srv"))


@pytest.fixture
def clock():
    return FakeClock(BIRTH)


@pytest.fixture
def make_body(cfg, clock, tmp_path):
    def build(model, lifespan=None, config=None):
        c = config or cfg
        ledger = Ledger(c.state_dir / "ledger.json", BIRTH, c.daily_energy_usd, c.borrow_limit_usd)
        sandbox = LocalSandbox(c.home_dir)
        return Body(
            cfg=c, clock=clock, ledger=ledger, lifespan=lifespan, model=model, sandbox=sandbox,
            log=RunLog(c.log_dir, TZ), system="SYSTEM", tools=tool_definitions(c), tz=TZ,
        )

    return build
