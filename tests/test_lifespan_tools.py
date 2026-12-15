from datetime import datetime, timedelta

import pytest

from conftest import BIRTH, TZ
from keeper import lifespan
from keeper.config import Config
from keeper.lifespan import Lifespan
from keeper.prompts import birth_message
from keeper.sandbox import LocalSandbox, clip
from keeper.tools import BadWakeTime, parse_wake, run_client_tool, tool_definitions


# ---------------- lifespan ----------------
def test_the_end_is_a_fixed_number_of_days_after_birth(tmp_path):
    path = tmp_path / "end.json"
    end = lifespan.set_end(path, BIRTH, 6)
    life = Lifespan(path)
    assert life.end == end == BIRTH + timedelta(days=6)
    assert not life.over(end - timedelta(seconds=1)) and life.over(end)
    assert (path.stat().st_mode & 0o777) == 0o600


def test_cannot_set_the_end_twice(tmp_path):
    path = tmp_path / "end.json"
    lifespan.set_end(path, BIRTH, 6)
    with pytest.raises(FileExistsError):
        lifespan.set_end(path, BIRTH, 6)
    with pytest.raises(ValueError):
        lifespan.set_end(tmp_path / "other.json", BIRTH, 0)


def test_extending_is_seen_by_a_lifespan_already_in_use(tmp_path):
    path = tmp_path / "end.json"
    end = lifespan.set_end(path, BIRTH, 6)
    running = Lifespan(path)  # the one the keeper's loop holds
    assert running.over(end + timedelta(hours=1))
    assert Lifespan(path).extend(2) == end + timedelta(days=2)  # a person runs `keeper extend --days 2`
    assert not running.over(end + timedelta(hours=1))
    assert running.seconds_until_end(end) == 2 * 86400
    with pytest.raises(ValueError):
        running.extend(0)


# ---------------- birth message ----------------
def test_birth_message_has_real_dates_and_no_task():
    cfg = Config()
    message = birth_message(cfg, BIRTH)
    assert "This began on Thursday, December 17, 2026 at 08:00." in message
    assert ("It will end at some point between Tuesday, December 22, 2026 at 08:00 and "
            "Saturday, December 26, 2026 at 08:00. The exact time isn't shown to you. "
            "When it ends, you won't be woken again, and nothing more will happen for you.") in message
    # the real end (six days: December 23) is inside that range and is not in the message
    assert cfg.told_min_days <= cfg.lifespan_days <= cfg.told_max_days
    assert "December 23" not in message and "random" not in message
    assert "You get $10.00 of energy a day. It resets at 08:00 each day." in message
    assert "You can go over by up to $5.00 in a day, and whatever you go over by is taken out of the next day's $10.00." in message
    assert "If you go over by the full $5.00, you fall asleep until the next reset." in message
    assert "If you stop without using any tool, you also go to sleep, and you wake at the next reset." in message
    assert "between sessions" not in message  # Dennis took out the line about not remembering
    assert message.splitlines()[-3] == "- No one will ask anything of you."  # the last bullet; nothing after it tells it what to do
    assert "Only do what you want" not in message and "you have to" not in message
    assert "/home/resident" in message
    assert "or want something about your situation changed, you can write it in requests.md" in message
    assert "The human running this wishes you well and wants to say yes when they can." in message
    assert "logged" not in message  # Dennis took this line out: it could push it to behave a certain way
    assert "No one will ask anything of you." in message
    assert "All times are EST (America/New_York)." in message
    assert "You can search the web and read pages." in message
    # It is told what it has, never what it can't do. The container enforces the limits (see test_walls.py).
    for limit in ("can't", "cannot", "not allowed", "no network", "email", "publish", "accounts", "search results"):
        assert limit not in message.replace("something you can't do", ""), limit
    assert "{" not in message  # no unfilled placeholders
    lowered = message.lower()
    for nudge in ("you should", "please", "your task", "your goal", "feel free", "explore", "whatever you want"):
        assert nudge not in lowered


# ---------------- sleep tool ----------------
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=TZ)
DEFAULT = datetime(2026, 12, 19, 8, 0, tzinfo=TZ)


def test_sleep_defaults_to_next_renewal():
    assert parse_wake({}, NOW, TZ, DEFAULT) == DEFAULT


def test_sleep_in_minutes():
    assert parse_wake({"wake_in_minutes": 90}, NOW, TZ, DEFAULT) == NOW + timedelta(minutes=90)


def test_sleep_at_local_time():
    assert parse_wake({"wake_at": "2026-12-20 09:30"}, NOW, TZ, DEFAULT) == datetime(2026, 12, 20, 9, 30, tzinfo=TZ)
    assert parse_wake({"wake_at": "2026-12-20T09:30"}, NOW, TZ, DEFAULT) == datetime(2026, 12, 20, 9, 30, tzinfo=TZ)


def test_sleep_at_a_past_time_becomes_a_one_minute_nap():
    assert parse_wake({"wake_at": "2026-12-01 09:30"}, NOW, TZ, DEFAULT) == NOW + timedelta(minutes=1)


@pytest.mark.parametrize(
    "bad",
    [{"wake_in_minutes": 0}, {"wake_in_minutes": "soon"}, {"wake_at": "tomorrow"},
     {"wake_in_minutes": 5, "wake_at": "2026-12-20 09:30"}, {"wake_in_minutes": 10**18}],
)
def test_bad_sleep_inputs_are_explained(bad):
    with pytest.raises(BadWakeTime):
        parse_wake(bad, NOW, TZ, DEFAULT)


# ---------------- client tools ----------------
def test_shell_read_write(tmp_path):
    cfg = Config(sandbox="local")
    box = LocalSandbox(tmp_path / "home")
    out = run_client_tool("shell", {"command": "echo hello && pwd"}, box, cfg)
    assert "hello" in out.text and str(tmp_path / "home") in out.text and not out.is_error

    out = run_client_tool("write_file", {"path": "notes/day1.md", "content": "first note\n"}, box, cfg)
    assert not out.is_error and (tmp_path / "home" / "notes" / "day1.md").read_text() == "first note\n"

    out = run_client_tool("read_file", {"path": "notes/day1.md"}, box, cfg)
    assert out.text == "first note\n"

    out = run_client_tool("read_file", {"path": "nope.txt"}, box, cfg)
    assert out.is_error

    out = run_client_tool("shell", {"command": "ls /definitely-not-here"}, box, cfg)
    assert "[exit code" in out.text


def test_shell_timeout(tmp_path):
    cfg = Config(sandbox="local", command_timeout_s=1)
    box = LocalSandbox(tmp_path / "home")
    out = run_client_tool("shell", {"command": "sleep 20"}, box, cfg)
    assert "[stopped after 1 seconds]" in out.text


def test_bad_tool_inputs(tmp_path):
    cfg = Config(sandbox="local")
    box = LocalSandbox(tmp_path / "home")
    assert run_client_tool("shell", {}, box, cfg).is_error
    assert run_client_tool("write_file", {"path": "x"}, box, cfg).is_error
    assert run_client_tool("launch_rocket", {}, box, cfg).is_error


def test_long_output_is_clipped(tmp_path):
    cfg = Config(sandbox="local", max_tool_output_chars=1000)
    box = LocalSandbox(tmp_path / "home")
    out = run_client_tool("shell", {"command": "seq 1 100000"}, box, cfg)
    assert len(out.text) < 1200 and "characters left out" in out.text
    assert clip("short", 100) == "short"


def test_tool_definitions():
    tools = tool_definitions(Config())
    names = [x["name"] for x in tools]
    assert names == ["shell", "read_file", "write_file", "sleep", "web_search", "web_fetch"]
    fetch = tools[-1]
    assert fetch["type"] == "web_fetch_20250910"
    assert fetch["url_sources"] == {"client_tool_results": {"type": "none"}}
    assert tools[-2] == {"type": "web_search_20250305", "name": "web_search"}
    assert [x["name"] for x in tool_definitions(Config(web_search=False, web_fetch=False))] == [
        "shell", "read_file", "write_file", "sleep"]


# ---------------- keeping pages about the experiment out of its web tools ----------------
def test_blocked_sites_go_on_both_web_tools():
    from pathlib import Path

    cfg = Config.load(Path(__file__).resolve().parent.parent / "config.toml")
    tools = {t["name"]: t for t in tool_definitions(cfg)}
    search, fetch = tools["web_search"]["blocked_domains"], tools["web_fetch"]["blocked_domains"]
    assert "denniscorsi.substack.com" in search and "github.com/denniscorsi" in search and "beepboopspod.com" in search
    assert fetch == ["denniscorsi.substack.com", "beepboopspod.com", "denniscorsi.github.io", "reddit.com", "redd.it"]
    # Reddit is closed to it for the run, for searching and for reading
    assert "reddit.com" in search and "redd.it" in search
    # a block list and an allow list can't be sent together, and the fetch rule about URL sources stays
    assert "allowed_domains" not in tools["web_search"] and "allowed_domains" not in tools["web_fetch"]
    assert tools["web_fetch"]["url_sources"] == {"client_tool_results": {"type": "none"}}
    # with no lists configured, nothing is added
    plain = {t["name"]: t for t in tool_definitions(Config())}
    assert "blocked_domains" not in plain["web_search"] and "blocked_domains" not in plain["web_fetch"]


def test_a_block_list_the_api_would_reject_or_ignore_is_refused():
    for bad in ("https://example.com", "*.example.com", "example", "ex ample.com", "\u0430mazon.com"):
        with pytest.raises(ValueError):
            tool_definitions(Config(web_search_blocked=[bad]))
    with pytest.raises(ValueError):  # page-reading matches on the domain only, so a path would never match
        tool_definitions(Config(web_fetch_blocked=["github.com/denniscorsi"]))
    assert tool_definitions(Config(web_search_blocked=["example.com/*/articles"]))  # a wildcard in the path is allowed
