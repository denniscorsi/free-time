"""Notes between two residents: what gets delivered, when, and what never does."""

import os
from datetime import timedelta

from conftest import BIRTH, TZ, FakeModel, msg, text, tool_use
from keeper.clock import FakeClock
from keeper.config import Config
from keeper.mail import Mail
from keeper.main import EXIT_NEEDS_A_PERSON, RunState, cmd_init, run_loop
from keeper.model import ModelFatal
from keeper.sandbox import LocalSandbox
from keeper.session import run_session

WAKE = "Thursday, December 17, 2026, 08:00\nEnergy: $10.00 left today. Resets at 08:00."
LATER = BIRTH + timedelta(hours=1)


def pair(tmp_path, **overrides):
    """Two residents on one server. `told` has its mail folders from the start; `untold` has nothing."""
    told_cfg = Config(sandbox="local", base_dir=str(tmp_path / "a"), mail_peer_home=str(tmp_path / "b" / "home"),
                      mail_open_boxes=True, mail_settle_s=0, **overrides)
    untold_cfg = Config(sandbox="local", base_dir=str(tmp_path / "b"), mail_peer_home=str(tmp_path / "a" / "home"),
                        mail_settle_s=0, **overrides)
    told = Mail(told_cfg, LocalSandbox(told_cfg.home_dir), TZ)
    untold = Mail(untold_cfg, LocalSandbox(untold_cfg.home_dir), TZ)
    return told_cfg, told, untold_cfg, untold


def test_off_unless_a_peer_is_set(tmp_path):
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "solo"))
    mail = Mail(cfg, LocalSandbox(cfg.home_dir), TZ)
    assert not mail.enabled and mail.collect(LATER) == []
    assert not (cfg.home_dir / "mail").exists()


def test_a_note_crosses_once_and_the_untold_one_gets_its_boxes_only_then(tmp_path):
    told_cfg, told, untold_cfg, untold = pair(tmp_path)
    assert told.open_boxes()
    assert (told_cfg.home_dir / "mail" / "outbox").is_dir() and (told_cfg.home_dir / "mail" / "inbox").is_dir()
    assert not (untold_cfg.home_dir / "mail").exists()  # the untold one has no sign of any of this
    assert untold.collect(LATER) == [] and not (untold_cfg.home_dir / "mail").exists()

    (told_cfg.home_dir / "mail" / "outbox" / "hello.md").write_text("Is anyone there?")
    arrived = untold.collect(LATER)
    assert arrived == ["mail/inbox/1217-0900-00-hello.md".replace("0900-00", "090000")]
    assert (untold_cfg.home_dir / arrived[0]).read_text() == "Is anyone there?"
    assert (untold_cfg.home_dir / "mail" / "outbox").is_dir()  # an empty outbox appears beside the first note
    assert (told_cfg.home_dir / "mail" / "outbox" / "hello.md").exists()  # the sender keeps its copy
    assert Mail.announce(arrived) == "New in your folder: mail/inbox/1217-090000-hello.md."

    assert untold.collect(LATER + timedelta(minutes=5)) == []  # not delivered twice

    # a reply goes back the same way
    (untold_cfg.home_dir / "mail" / "outbox" / "re.txt").write_text("Yes. Who are you?")
    back = told.collect(LATER + timedelta(minutes=6))
    assert len(back) == 1 and (told_cfg.home_dir / back[0]).read_text() == "Yes. Who are you?"

    # a changed note is a new note
    (told_cfg.home_dir / "mail" / "outbox" / "hello.md").write_text("Is anyone there? I'm at /home/resident.")
    again = untold.collect(LATER + timedelta(minutes=10))
    assert len(again) == 1 and again[0] != arrived[0]
    assert len(list((untold_cfg.home_dir / "mail" / "inbox").iterdir())) == 2


def test_only_plain_small_safely_named_files_cross(tmp_path):
    told_cfg, told, untold_cfg, untold = pair(tmp_path, mail_max_bytes=100)
    told.open_boxes()
    out = told_cfg.home_dir / "mail" / "outbox"
    secret = tmp_path / "secret.txt"
    secret.write_text("the real end date")
    os.symlink(secret, out / "link.md")                 # a link out of its folder
    (out / "big.md").write_text("x" * 101)              # over the size limit
    (out / ".hidden").write_text("dotfile")             # name starts with a dot
    (out / "odd;name$(x).md").write_text("odd name")    # characters outside the plain set
    (out / "folder").mkdir()                            # not a file
    (out / "ok note-1.md").write_text("fine")
    arrived = untold.collect(LATER)
    assert [p.split("-", 2)[2] for p in arrived] == ["ok note-1.md"]
    inbox = untold_cfg.home_dir / "mail" / "inbox"
    assert [p.read_text() for p in inbox.iterdir()] == ["fine"]
    assert "the real end date" not in "".join(p.read_text() for p in inbox.iterdir())


def test_a_linked_folder_is_never_followed(tmp_path):
    """A resident can't point its outbox, or its whole mail folder, at another place on the server."""
    told_cfg, told, untold_cfg, untold = pair(tmp_path)
    vault = tmp_path / "etc-keeper"
    vault.mkdir()
    (vault / "env").write_text("ANTHROPIC_API_KEY=sk-ant-secret")
    (vault / "run.json").write_text('{"ends": "the real end date"}')
    inbox = untold_cfg.home_dir / "mail" / "inbox"

    # the outbox itself is a link
    (told_cfg.home_dir / "mail").mkdir(parents=True)
    os.symlink(vault, told_cfg.home_dir / "mail" / "outbox")
    assert untold.collect(LATER) == [] and not inbox.exists()

    # the whole mail folder is a link to a place that has an outbox in it
    (told_cfg.home_dir / "mail" / "outbox").unlink()
    (told_cfg.home_dir / "mail").rmdir()
    (vault / "outbox").mkdir()
    (vault / "outbox" / "env").write_text("ANTHROPIC_API_KEY=sk-ant-secret")
    os.symlink(vault, told_cfg.home_dir / "mail")
    assert untold.collect(LATER) == [] and not inbox.exists()

    # a real outbox with a real note still works afterwards
    (told_cfg.home_dir / "mail").unlink()
    (told_cfg.home_dir / "mail" / "outbox").mkdir(parents=True)
    (told_cfg.home_dir / "mail" / "outbox" / "hello.md").write_text("hi")
    assert len(untold.collect(LATER)) == 1
    assert [p.read_text() for p in inbox.iterdir()] == ["hi"]


def test_a_note_still_being_written_waits(tmp_path):
    told_cfg, told, untold_cfg, untold = pair(tmp_path)
    untold.cfg.mail_settle_s = 5.0
    told.open_boxes()
    note = told_cfg.home_dir / "mail" / "outbox" / "draft.md"
    note.write_text("half a thou")
    os.utime(note, (LATER.timestamp(), LATER.timestamp()))
    assert untold.collect(LATER + timedelta(seconds=2)) == []
    assert len(untold.collect(LATER + timedelta(seconds=6))) == 1


def test_a_note_arrives_between_actions_while_awake(make_body, clock, cfg, tmp_path):
    peer_home = tmp_path / "peer" / "home"
    (peer_home / "mail" / "outbox").mkdir(parents=True)
    cfg.mail_peer_home, cfg.mail_settle_s = str(peer_home), 0
    model = FakeModel(
        [
            msg([tool_use("t1", "shell", {"command": "echo one"})], "tool_use"),
            msg([tool_use("t2", "shell", {"command": "echo two"})], "tool_use"),
            msg([text("Going to sleep."), tool_use("t3", "sleep", {"wake_in_minutes": 60})], "tool_use"),
        ],
        clock,
    )
    body = make_body(model)
    body.mail = Mail(cfg, body.sandbox, TZ)

    real_create = model.create

    def create(system, tools, messages):  # the note is written while the resident is thinking about its second step
        if len(model.calls) == 1:
            (peer_home / "mail" / "outbox" / "hi.md").write_text("hello from next door")
        return real_create(system, tools, messages)

    model.create = create
    end = run_session(body, 1, WAKE)
    assert end.how == "sleep"
    first_result = model.calls[1]["messages"][2]["content"][-1]["content"]
    second_result = model.calls[2]["messages"][4]["content"][-1]["content"]
    assert "New in your folder" not in first_result  # nothing had been sent yet
    assert second_result.rstrip().endswith("-hi.md.") and "New in your folder: mail/inbox/" in second_result
    inbox = list((cfg.home_dir / "mail" / "inbox").iterdir())
    assert len(inbox) == 1 and inbox[0].read_text() == "hello from next door"
    transcript = (cfg.log_dir / "session-0001.md").read_text()
    assert "New in your folder: mail/inbox/" in transcript


def test_a_note_waits_for_a_sleeping_resident_and_is_announced_at_its_wake(tmp_path):
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"), mail_peer_home=str(tmp_path / "peer" / "home"),
                 mail_settle_s=0)
    clock = FakeClock(BIRTH)
    assert cmd_init(cfg, None, clock) == 0
    box = LocalSandbox(cfg.home_dir)
    outbox = tmp_path / "peer" / "home" / "mail" / "outbox"
    state = {"n": 0}

    def script(messages):
        last = messages[-1]
        if last["role"] == "user" and isinstance(last["content"], str):
            state["n"] += 1
            if state["n"] > 3:
                return ModelFatal("stop the test here")
            if state["n"] == 1:  # the other one writes while this one is in its first session, about to sleep
                outbox.mkdir(parents=True)
            return msg([text("resting"), tool_use(f"s{state['n']}", "sleep", {"wake_in_minutes": 600})], "tool_use")
        raise AssertionError("no tool results expected")

    model = FakeModel(script, clock, seconds_per_call=30)
    real_sleep = clock.sleep

    def sleep(seconds):  # the note lands while the resident is asleep after session 1
        if state["n"] == 1 and not (outbox / "note.md").exists():
            (outbox / "note.md").write_text("are you awake?")
        real_sleep(seconds)

    clock.sleep = sleep
    assert run_loop(cfg, clock, model, box) == EXIT_NEEDS_A_PERSON
    wakes = [c["messages"][0]["content"] for c in model.calls]
    assert "New in your folder" not in wakes[0]
    assert "New in your folder: mail/inbox/" in wakes[1] and wakes[1].count("note.md") == 1
    assert "New in your folder" not in wakes[2]  # announced once
    assert RunState.load(cfg.state_dir / "run.json").sessions == 3
    # no mail_open_boxes: the folders only exist because a note arrived
    assert (cfg.home_dir / "mail" / "outbox").is_dir()


def test_the_told_one_has_its_boxes_from_its_next_wake(tmp_path):
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"), mail_peer_home=str(tmp_path / "peer" / "home"),
                 mail_open_boxes=True)
    clock = FakeClock(BIRTH)
    assert cmd_init(cfg, None, clock) == 0
    seen = {}

    def script(messages):
        if "first" in seen:
            return ModelFatal("stop the test here")
        seen["first"] = sorted(p.name for p in (cfg.home_dir / "mail").iterdir())
        return msg([tool_use("s", "sleep", {"wake_in_minutes": 60})], "tool_use")

    assert run_loop(cfg, clock, FakeModel(script, clock), LocalSandbox(cfg.home_dir)) == EXIT_NEEDS_A_PERSON
    assert seen["first"] == ["inbox", "outbox"]  # there before it looks, and empty
