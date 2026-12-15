"""Whole-run simulations: days of fake time, a scripted model, a real folder and a real git remote."""

import dataclasses
import json
import subprocess
from datetime import datetime, timedelta

import pytest

from conftest import BIRTH, TZ, FakeModel, msg, text, tool_use
from keeper.clock import FakeClock
from keeper.config import Config
from keeper.ledger import Ledger
from keeper.lifespan import Lifespan
from keeper.main import EXIT_NEEDS_A_PERSON, RunState, cmd_extend, cmd_grant, cmd_init, cmd_status, rehearse, run_loop
from keeper.model import ModelFatal
from keeper.sandbox import LocalSandbox


def start(tmp_path, **overrides):
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"), **overrides)
    clock = FakeClock(BIRTH)
    assert cmd_init(cfg, None, clock) == 0
    return cfg, clock, LocalSandbox(cfg.home_dir)


def diary_model(clock, nap_minutes=180, out_tokens=2000):
    """Each session: append a line to a diary, then sleep for a few hours."""
    state = {"n": 0}

    def script(messages):
        last = messages[-1]
        if last["role"] == "user" and isinstance(last["content"], str):  # a wake message
            state["n"] += 1
            return msg([tool_use(f"d{state['n']}", "shell", {"command": f"echo entry {state['n']} >> diary.txt"})],
                       "tool_use", out=out_tokens)
        return msg([text("resting"), tool_use(f"s{state['n']}", "sleep", {"wake_in_minutes": nap_minutes})],
                   "tool_use", out=out_tokens)

    return FakeModel(script, clock, seconds_per_call=30)


def test_init_creates_a_run(tmp_path, capsys):
    cfg, clock, _ = start(tmp_path)
    out = capsys.readouterr().out
    assert "No one will ask anything of you." in out and "It will end:" in out
    st = RunState.load(cfg.state_dir / "run.json")
    assert st.birth == BIRTH and st.next_wake == BIRTH and st.sessions == 0
    assert (cfg.state_dir / "birth_message.txt").read_text().startswith("You are running on a computer")
    assert cmd_init(cfg, None, clock) == 1  # never over an existing run


def test_init_with_a_future_birth_time(tmp_path):
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"))
    clock = FakeClock(BIRTH)
    assert cmd_init(cfg, "2026-12-16 08:00", clock) == 1  # in the past
    assert cmd_init(cfg, "garbage", clock) == 1
    assert cmd_init(cfg, "2026-12-18 08:00", clock) == 0
    st = RunState.load(cfg.state_dir / "run.json")
    assert st.birth.astimezone(TZ) == datetime(2026, 12, 18, 8, 0, tzinfo=TZ)


def test_a_whole_life(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    cfg, clock, box = start(tmp_path)
    subprocess.run(["git", "clone", "-q", str(remote), str(cfg.archive_dir)], check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-q", "-b", "main"], cwd=cfg.archive_dir, check=True)
    subprocess.run(["git", "-c", "user.name=k", "-c", "user.email=k@x", "commit", "-q", "--allow-empty", "-m", "start"],
                   cwd=cfg.archive_dir, check=True)
    subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=cfg.archive_dir, check=True, capture_output=True)

    model = diary_model(clock)
    assert run_loop(cfg, clock, model, box) == 0

    st = RunState.load(cfg.state_dir / "run.json")
    assert st.ended and st.ended["reason"] == "lifespan" and st.next_wake is None
    ended = datetime.fromisoformat(st.ended["at"])
    assert BIRTH + timedelta(days=6) <= ended <= BIRTH + timedelta(days=6, minutes=10)

    # It woke roughly every three hours for its whole life, and remembered through its folder.
    lines = (cfg.home_dir / "diary.txt").read_text().splitlines()
    assert lines[0] == "entry 1" and len(lines) == st.sessions
    assert 6 * 8 - 2 <= st.sessions <= 6 * 8 + 2

    ledger = Ledger(cfg.state_dir / "ledger.json", BIRTH, cfg.daily_energy_usd, cfg.borrow_limit_usd)
    assert 0 < ledger.total <= cfg.total_cap_usd

    # Every wake-up used the frozen birth message as the system prompt and a bare wake message.
    birth_text = (cfg.state_dir / "birth_message.txt").read_text()
    assert all(c["system"] == birth_text for c in model.calls)
    first = model.calls[0]["messages"][0]["content"]
    assert first == "Thursday, December 17, 2026, 08:00\nEnergy: $10.00 left today. Resets at 08:00."

    # The archive reached the remote, with the diary, the logs and the final status...
    phone = tmp_path / "phone"
    subprocess.run(["git", "clone", "-q", str(remote), str(phone)], check=True, capture_output=True)
    assert (phone / "home" / "diary.txt").read_text().splitlines() == lines
    assert json.loads((phone / "status.json").read_text())["state"] == "ended"
    timeline = (phone / "logs" / "timeline.md").read_text()
    assert "Session 1:" in timeline and "The run ended" in timeline
    # The end time was visible to the person (status) but never to the resident:
    # not in its system prompt, not in any message it was sent, not in its folder.
    end = Lifespan(cfg.state_dir / "end.json").end.astimezone(TZ)
    assert end == (BIRTH + timedelta(days=6)).astimezone(TZ)
    seen_by_resident = birth_text + "".join(
        m["content"] if isinstance(m["content"], str) else json.dumps([b for b in m["content"] if isinstance(b, dict)])
        for c in model.calls for m in c["messages"] if m["role"] == "user")
    assert "December 23" not in birth_text  # the day itself comes up in wake-up dates, but never as the end
    for form in (end.isoformat(), end.isoformat(timespec="minutes"), str(int(end.timestamp()))):
        assert form not in seen_by_resident
        for path in cfg.home_dir.rglob("*"):
            if path.is_file():
                assert form not in path.read_text(errors="replace")
    assert "between Tuesday, December 22, 2026 at 08:00 and Saturday, December 26, 2026 at 08:00" in birth_text

    # Running again after the end does nothing.
    calls = len(model.calls)
    assert run_loop(cfg, clock, model, box) == 0 and len(model.calls) == calls


def test_spending_stays_under_the_cap_even_when_it_burns_everything(tmp_path):
    cfg, clock, box = start(tmp_path)

    def greedy(_messages):  # never sleeps on its own; $1.00 a call
        return msg([tool_use("t", "shell", {"command": "true"})], "tool_use", inp=0, out=25_000)

    assert run_loop(cfg, clock, FakeModel(greedy, clock, seconds_per_call=60), box) == 0
    st = RunState.load(cfg.state_dir / "run.json")
    ledger = Ledger(cfg.state_dir / "ledger.json", BIRTH, cfg.daily_energy_usd, cfg.borrow_limit_usd)
    assert st.ended["reason"] in ("lifespan", "cap")
    assert ledger.total <= 9 * 10 + 5 + 1.0  # nine days, one borrow, at most one call of overshoot
    assert ledger.total < 100
    timeline = (cfg.log_dir / "timeline.md").read_text()
    assert "ended by exhausted" in timeline
    # After the first day it wakes at each renewal with half a day's energy, because it keeps borrowing.
    second = json.loads((cfg.log_dir / "session-0002.jsonl").read_text().splitlines()[0])
    woke, recap = second["message"].split("\n\n")
    assert woke.splitlines() == [
        "Friday, December 18, 2026, 08:00",
        "Energy: $5.00 left today. Resets at 08:00. ($5.00 of today's was spent yesterday.)",
        "You ran out of energy and fell asleep.",
    ]
    assert recap.splitlines() == [
        f"Your earlier sessions (each one's record is in {cfg.past_dir}):",
        "- Session 1: Thu Dec 17, 08:00 to 08:15. 15 commands. Ran out of energy and fell asleep until Fri Dec 18, 08:00.",
    ]


def test_hard_cap_ends_the_run(tmp_path):
    cfg, clock, box = start(tmp_path, total_cap_usd=3.0)

    def greedy(_messages):
        return msg([tool_use("t", "shell", {"command": "true"})], "tool_use", inp=0, out=25_000)

    assert run_loop(cfg, clock, FakeModel(greedy, clock), box) == 0
    st = RunState.load(cfg.state_dir / "run.json")
    assert st.ended["reason"] == "cap"
    assert Ledger(cfg.state_dir / "ledger.json", BIRTH, 10, 5).total == pytest.approx(3.0)


def test_replies_are_delivered_and_announced_once(tmp_path):
    cfg, clock, box = start(tmp_path)
    (cfg.archive_dir / "from-human").mkdir(parents=True)
    (cfg.archive_dir / "from-human" / "replies.md").write_text("Dec 17: yes to the first request.")
    model = diary_model(clock, nap_minutes=24 * 60)
    # stop the simulation after three sessions by making the fourth call fatal
    real = model.script

    def three_sessions(messages):
        if len([c for c in model.calls if isinstance(c["messages"][-1]["content"], str)]) > 3:
            return ModelFatal("stop the test here")
        return real(messages)

    model.script = three_sessions
    assert run_loop(cfg, clock, model, box) == EXIT_NEEDS_A_PERSON
    assert (cfg.home_dir / "replies.md").read_text() == "Dec 17: yes to the first request."
    wakes = [c["messages"][0]["content"] for c in model.calls if len(c["messages"]) == 1]
    assert "replies.md has changed since you last slept." in wakes[0]
    assert all("replies.md" not in w for w in wakes[1:3])
    st = RunState.load(cfg.state_dir / "run.json")
    assert st.sessions == 3 and not st.in_session and not st.ended


def test_restart_in_the_middle_of_a_session(tmp_path):
    cfg, clock, box = start(tmp_path)
    st = RunState.load(cfg.state_dir / "run.json")
    st.sessions, st.in_session = 4, True
    st.save()
    model = FakeModel([msg([tool_use("s", "sleep", {})], "tool_use"), ModelFatal("stop the test here")], clock)
    assert run_loop(cfg, clock, model, box) == EXIT_NEEDS_A_PERSON
    wake = model.calls[0]["messages"][0]["content"]
    assert wake.splitlines()[0] == "Thursday, December 17, 2026, 08:05"
    woke, recap = wake.split("\n\n")
    assert woke.splitlines()[-1] == "Your last session was cut short by a technical fault."
    assert recap.splitlines()[-1] == "- Session 4: cut short by a technical fault."
    assert "cut short by a technical fault" in (cfg.past_dir / "session-0004.md").read_text()
    assert "interrupted by a keeper restart" in (cfg.log_dir / "timeline.md").read_text()


def test_bad_api_key_stops_cleanly_before_any_session_counts(tmp_path):
    cfg, clock, box = start(tmp_path)
    assert run_loop(cfg, clock, FakeModel([ModelFatal("401")], clock), box) == EXIT_NEEDS_A_PERSON
    st = RunState.load(cfg.state_dir / "run.json")
    assert st.sessions == 0 and not st.in_session and st.ended is None


def test_rehearsal_report(tmp_path):
    cfg = dataclasses.replace(Config(sandbox="local"), daily_energy_usd=1.5, borrow_limit_usd=0.0, total_cap_usd=1.5)
    clock = FakeClock(BIRTH)
    base = tmp_path / "rehearsal"
    box = LocalSandbox(base / "home")
    search = [
        {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "Jersey City weather"}},
        {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [
            {"type": "web_search_result", "url": "https://example.com/w", "title": "Weather", "encrypted_content": "abc"}]},
        {"type": "server_tool_use", "id": "srvtoolu_2", "name": "web_fetch", "input": {"url": "https://example.com/w"}},
        {"type": "web_fetch_tool_result", "tool_use_id": "srvtoolu_2", "content": {
            "type": "web_fetch_result", "url": "https://example.com/w", "retrieved_at": "2026-12-17T13:00:00Z",
            "content": {"type": "document", "title": "Weather",
                        "source": {"type": "text", "media_type": "text/plain", "data": "Cold and clear."}}}},
        tool_use("t4", "sleep", {"wake_in_minutes": 1}),
    ]
    model = FakeModel(
        [
            msg([tool_use("t1", "shell", {"command": "echo hello"})], "tool_use"),
            msg([tool_use("t2", "write_file", {"path": "test.txt", "content": "ok"})], "tool_use", cache_read=900),
            msg([tool_use("t3", "read_file", {"path": "test.txt"})], "tool_use", cache_read=1200),
            msg(search, "tool_use", cache_read=1500, searches=1),
        ],
        clock,
    )
    passed, report = rehearse(cfg, clock, model, box, base)
    assert passed, report
    assert not any("MISSING" in line or "CHECK" in line for line in report)
    transcript = (base / "logs" / "session-0001.md").read_text()
    assert "[Weather](https://example.com/w)" in transcript and "Cold and clear." in transcript

    # and a run that skips steps is reported as such
    model = FakeModel([msg([tool_use("t1", "shell", {"command": "echo hello"})], "tool_use"), msg([text("done")])], clock)
    passed, report = rehearse(cfg, clock, model, box, base)
    assert not passed and any("MISSING tool used: web_search" in line for line in report)


def test_shipped_config_file_loads():
    from pathlib import Path

    cfg = Config.load(Path(__file__).resolve().parent.parent / "config.toml")
    assert cfg.model == "claude-fable-5-2" and cfg.sandbox == "docker"
    assert cfg.daily_energy_usd == 10.0 and cfg.borrow_limit_usd == 5.0 and cfg.total_cap_usd == 96.0
    assert cfg.prices.input == 8.0 and cfg.prices.output == 40.0 and cfg.prices.cache_read == 0.20
    # six days of energy plus one borrow must fit under the cap, and the cap under $100
    assert cfg.lifespan_days == 6
    assert cfg.lifespan_days * cfg.daily_energy_usd + cfg.borrow_limit_usd <= cfg.total_cap_usd < 100
    with pytest.raises(ValueError):
        bad = Path(__file__).parent / "_bad.toml"
        bad.write_text("no_such_setting = 1\n")
        try:
            Config.load(bad)
        finally:
            bad.unlink()


def test_waits_when_the_sandbox_is_not_answering(tmp_path):
    cfg, clock, box = start(tmp_path)

    class Flaky(LocalSandbox):
        failures = 3

        def run(self, command, timeout):
            if command == "true" and self.failures:
                self.failures -= 1
                from keeper.sandbox import ExecResult
                return ExecResult("Error response from daemon: container is not running", 1)
            return super().run(command, timeout)

    model = FakeModel([msg([tool_use("s", "sleep", {})], "tool_use"), ModelFatal("stop the test here")], clock)
    assert run_loop(cfg, clock, model, Flaky(cfg.home_dir)) == EXIT_NEEDS_A_PERSON
    assert model.calls[0]["messages"][0]["content"].splitlines()[0] == "Thursday, December 17, 2026, 08:03"
    assert (cfg.log_dir / "keeper.log").read_text().count("sandbox not ready") == 3


def test_status_shows_the_person_when_it_ends(tmp_path, capsys):
    cfg, clock, _ = start(tmp_path)
    capsys.readouterr()
    assert cmd_status(cfg) == 0
    shown = json.loads(capsys.readouterr().out)
    end = Lifespan(cfg.state_dir / "end.json").end
    assert datetime.fromisoformat(shown["ends"]) == end.replace(second=0, microsecond=0)
    assert end == BIRTH + timedelta(days=6)


def test_extending_a_running_life(tmp_path, capsys):
    cfg, clock, box = start(tmp_path)
    life = Lifespan(cfg.state_dir / "end.json")
    original = life.end
    model = diary_model(clock, nap_minutes=12 * 60)
    real = model.script
    granted = {"done": False}

    def script(messages):
        # On day 3 a person grants a request for three more days, while the keeper is running.
        if not granted["done"] and clock.now() > BIRTH + timedelta(days=3):
            granted["done"] = True
            assert cmd_extend(cfg, 3, clock) == 0
        return real(messages)

    model.script = script
    cfg.total_cap_usd = 200.0  # as the command tells the person to do
    assert run_loop(cfg, clock, model, box) == 0
    out = capsys.readouterr().out
    # six days plus three is day nine: still inside the range it was told, so its message is untouched
    assert "It will now end:" in out and "still inside the range it was told" in out
    told = (cfg.state_dir / "birth_message.txt").read_text()
    assert all(c["system"] == told for c in model.calls)
    st = RunState.load(cfg.state_dir / "run.json")
    ended = datetime.fromisoformat(st.ended["at"])
    assert st.ended["reason"] == "lifespan"
    assert original + timedelta(days=3) <= ended <= original + timedelta(days=3, minutes=10)
    assert "end moved later by 3" in (cfg.log_dir / "keeper.log").read_text()
    # can't extend a run that is over, and nonsense is refused
    assert cmd_extend(cfg, 1, clock) == 1


def test_extend_and_grant_refuse_bad_input(tmp_path, capsys):
    cfg, clock, _ = start(tmp_path)
    assert cmd_extend(cfg, 0, clock) == 1 and cmd_grant(cfg, -5, clock) == 1
    other = Config(sandbox="local", base_dir=str(tmp_path / "nowhere"))
    assert cmd_extend(other, 1, clock) == 1 and cmd_grant(other, 1, clock) == 1
    capsys.readouterr()
    assert cmd_grant(cfg, 3, clock) == 0
    assert "It now has $13.00 left today." in capsys.readouterr().out
    assert cmd_extend(cfg, 5, clock) == 0
    out = capsys.readouterr().out
    assert "above the keeper's cap" in out  # eleven days of energy no longer fits under $96
    assert "later than the latest date it was told (Saturday, December 26, 2026 at 08:00)" in out


def test_granted_energy_reaches_a_resident_that_ran_out(tmp_path):
    cfg, clock, box = start(tmp_path)
    calls = {"n": 0}

    def script(messages):
        calls["n"] += 1
        if calls["n"] == 16:  # asleep at the limit after 15 calls at $1; a person grants $2 before the next renewal
            raise AssertionError("should have been asleep")
        return msg([tool_use("t", "shell", {"command": "true"})], "tool_use", inp=0, out=25_000)

    model = FakeModel(script, clock, seconds_per_call=60)
    state = {"granted": False}
    real_sleep = clock.sleep

    def sleep(seconds):
        # While the keeper waits for the renewal, a person grants energy and asks for an earlier wake-up by hand.
        if not state["granted"] and calls["n"] == 15:
            state["granted"] = True
            assert cmd_grant(cfg, 2.0, clock) == 0
            st = RunState.load(cfg.state_dir / "run.json")
            assert st.next_wake == BIRTH + timedelta(days=1)  # it stays asleep until the renewal it was told about
            model.script = lambda _m: ModelFatal("stop the test here")
        real_sleep(seconds)

    clock.sleep = sleep
    assert run_loop(cfg, clock, model, box) == EXIT_NEEDS_A_PERSON
    wake = model.calls[-1]["messages"][0]["content"].splitlines()
    assert wake[0] == "Friday, December 18, 2026, 08:00"
    # Day 2: $10, minus the $3 still owed (15 spent against 10 + 2 granted).
    assert wake[1] == "Energy: $7.00 left today. Resets at 08:00. ($3.00 of today's was spent yesterday.)"


def test_birth_message_edits_are_picked_up_at_the_next_wake(tmp_path):
    cfg, clock, box = start(tmp_path)
    path = cfg.state_dir / "birth_message.txt"
    original = path.read_text()
    model = diary_model(clock, nap_minutes=60)
    real = model.script

    def script(messages):
        wakes = [c for c in model.calls if len(c["messages"]) == 1]
        if len(wakes) == 2 and path.read_text() == original:
            # During session 2, a person grants a request and updates the description to stay true.
            path.write_text(original.replace("read pages.", "read pages. You can publish to one blog."))
        if len(wakes) > 3:
            return ModelFatal("stop the test here")
        return real(messages)

    model.script = script
    assert run_loop(cfg, clock, model, box) == EXIT_NEEDS_A_PERSON
    by_session = {}
    for c in model.calls:
        by_session.setdefault(c["messages"][0]["content"], set()).add(c["system"])
    systems = list(by_session.values())
    assert all(len(v) == 1 for v in systems)  # never changes in the middle of a session
    assert "publish to one blog" not in next(iter(systems[1])) and "publish to one blog" in next(iter(systems[2]))
