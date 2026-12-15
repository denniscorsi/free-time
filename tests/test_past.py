"""The resident's automatic record of its earlier sessions."""

from datetime import timedelta

from conftest import BIRTH, TZ, FakeModel, msg, text, thinking, tool_use
from keeper.clock import FakeClock
from keeper.config import Config
from keeper.lifespan import Lifespan
from keeper.main import EXIT_NEEDS_A_PERSON, cmd_init, run_loop
from keeper.model import ModelFatal
from keeper.past import RECAP_LIMIT, Past, Tally
from keeper.prompts import birth_message
from keeper.sandbox import LocalSandbox


def test_the_one_line_summary_counts_what_it_did():
    tally = Tally()
    assert tally.summary() == "no actions"
    tally.see([
        {"type": "thinking", "thinking": "hm"},
        {"type": "tool_use", "name": "shell", "input": {"command": "ls"}},
        {"type": "tool_use", "name": "shell", "input": {"command": "pwd"}},
        {"type": "server_tool_use", "name": "web_search", "input": {"query": "tides"}},
        {"type": "server_tool_use", "name": "web_fetch", "input": {"url": "https://example.com"}},
        {"type": "tool_use", "name": "read_file", "input": {"path": "notes.md"}},
        {"type": "tool_use", "name": "write_file", "input": {"path": "poem.txt", "content": "x"}},
        {"type": "tool_use", "name": "write_file", "input": {"path": "poem.txt", "content": "y"}},
        {"type": "tool_use", "name": "sleep", "input": {}},
    ])
    assert tally.summary() == "2 commands, 1 search, 1 page opened, 1 file read, wrote poem.txt"


def test_the_birth_message_says_where_its_past_is():
    message = birth_message(Config(), BIRTH)
    assert ("- A record of each of your sessions is saved in /past. You can read it but not change it. "
            "When you wake, you're shown a list of your earlier sessions.") in message


def test_long_lists_keep_the_newest_sessions_and_point_to_the_rest(tmp_path):
    past = Past(tmp_path / "past", "/past", TZ)
    assert past.recap() == ""
    for n in range(1, RECAP_LIMIT + 6):
        past.index(f"Session {n}: something.")
    lines = past.recap().splitlines()
    assert lines[0] == "Your earlier sessions (each one's record is in /past):"
    assert lines[1] == "(5 older sessions are listed in /past/index.md)"
    assert lines[2] == "- Session 6: something." and lines[-1] == f"- Session {RECAP_LIMIT + 5}: something."


def test_it_can_look_back_at_a_session_it_never_wrote_down(tmp_path):
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"))
    clock = FakeClock(BIRTH)
    assert cmd_init(cfg, None, clock) == 0
    box = LocalSandbox(cfg.home_dir)
    past_dir = cfg.past_dir

    def script(messages):
        wakes = [c for c in model.calls if len(c["messages"]) == 1]
        session, step = len(wakes), len(messages)
        if session == 1:
            if step == 1:  # it thinks, says something, and runs a command. It saves nothing to its folder.
                return msg([thinking("I wonder what day it is."), text("Let me look around."),
                            tool_use("c1", "shell", {"command": "echo the tide is high"})], "tool_use")
            return msg([tool_use("s1", "sleep", {"wake_in_minutes": 120})], "tool_use")
        if session == 2:
            if step == 1:  # next session: it reads the record of the first one
                return msg([tool_use("r1", "read_file", {"path": f"{past_dir}/session-0001.md"})], "tool_use")
            return msg([tool_use("s2", "sleep", {"wake_in_minutes": 60})], "tool_use")
        return ModelFatal("stop the test here")

    model = FakeModel(script, clock)
    assert run_loop(cfg, clock, model, box) == EXIT_NEEDS_A_PERSON
    wakes = [c["messages"][0]["content"] for c in model.calls if len(c["messages"]) == 1]

    # The first wake-up has no past to list.
    assert wakes[0] == "Thursday, December 17, 2026, 08:00\nEnergy: $10.00 left today. Resets at 08:00."
    # The second lists the first session, mechanically: when, what it did, how it ended.
    woke, recap = wakes[1].split("\n\n")
    assert recap.splitlines() == [
        f"Your earlier sessions (each one's record is in {past_dir}):",
        "- Session 1: Thu Dec 17, 08:00 to 08:00. 1 command. Went to sleep until Thu Dec 17, 10:00.",
    ]
    # The third lists both.
    assert wakes[2].split("\n\n")[1].splitlines()[2].startswith("- Session 2: Thu Dec 17, 10:00")
    assert "1 file read. Went to sleep until Thu Dec 17, 11:0" in wakes[2]

    # The record of session 1 holds what it thought, said, did, and what came back.
    record = (past_dir / "session-0001.md").read_text()
    for piece in ("# Session 1", "Energy: $10.00 left today.", "I wonder what day it is.", "Let me look around.",
                  "echo the tide is high", "Result of shell:", "the tide is high", "This session ended at 08:00."):
        assert piece in record, piece
    # In session 2 it read that record with its ordinary file tool, and got it back.
    read_back = model.calls[-2]["messages"][-1]["content"][0]["content"]
    assert "I wonder what day it is." in read_back and "the tide is high" in read_back
    # The list of earlier sessions is not copied into each record (it would repeat without end).
    second = (past_dir / "session-0002.md").read_text()
    assert "(The list of your earlier sessions was shown here.)" in second and "- Session 1:" not in second
    # Its own folder is untouched: the record does not depend on anything it saved.
    assert list(cfg.home_dir.iterdir()) == []
    # Files are readable by its user, and nothing in them gives the real end time away.
    end = Lifespan(cfg.state_dir / "end.json").end.astimezone(TZ)
    assert end == (BIRTH + timedelta(days=6)).astimezone(TZ)
    for path in past_dir.iterdir():
        assert (path.stat().st_mode & 0o777) == 0o644
        assert "December 23" not in path.read_text() and end.isoformat() not in path.read_text()
