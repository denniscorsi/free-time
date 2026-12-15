import dataclasses
from datetime import timedelta

import pytest

from conftest import BIRTH, FakeModel, msg, text, thinking, tool_use
from keeper import lifespan
from keeper.lifespan import Lifespan
from keeper.model import ModelBadRequest, ModelFatal, ModelSpendLimit, ModelTransient
from keeper.session import run_session, wake_message

WAKE = "Thursday, December 17, 2026, 08:00\nEnergy: $10.00 left today. Resets at 08:00."


def only_tool_results(message):
    return message["role"] == "user" and all(b["type"] == "tool_result" for b in message["content"])


def test_acts_then_sleeps(make_body, clock, cfg):
    model = FakeModel(
        [
            msg([thinking("look around"), tool_use("t1", "shell", {"command": "echo hi > a.txt && cat a.txt"})], "tool_use"),
            msg([tool_use("t2", "write_file", {"path": "notes.md", "content": "day one"})], "tool_use"),
            msg([text("Enough for now."), tool_use("t3", "sleep", {"wake_in_minutes": 90})], "tool_use"),
        ],
        clock,
    )
    body = make_body(model)
    end = run_session(body, 1, WAKE)

    assert end.how == "sleep" and end.calls == 3
    assert end.wake == BIRTH + timedelta(seconds=60) + timedelta(minutes=90)
    assert (cfg.home_dir / "notes.md").read_text() == "day one"

    # First call: just the wake message. Later calls: assistant turn echoed, then tool results only.
    first, second, third = (c["messages"] for c in model.calls)
    assert first == [{"role": "user", "content": WAKE}]
    assert second[1]["role"] == "assistant" and second[1]["content"][0].type == "thinking"
    assert only_tool_results(second[2]) and only_tool_results(third[4])
    result = second[2]["content"][0]
    assert result["tool_use_id"] == "t1" and result["content"].startswith("hi\n")
    assert result["content"].endswith("left today]")  # the energy footer rides inside the tool result

    # energy: three calls at 1000 in / 200 out = 3 * (0.008 + 0.008)
    assert end.cost == pytest.approx(0.048)
    assert body.ledger.total == pytest.approx(0.048)
    transcript = (cfg.log_dir / "session-0001.md").read_text()
    assert "look around" in transcript and "Session ended** (sleep)" in transcript


def test_stopping_without_a_tool_means_waking_at_renewal(make_body, clock):
    body = make_body(FakeModel([msg([text("I'll just sit with this.")])], clock))
    end = run_session(body, 1, WAKE)
    assert end.how == "stopped" and end.wake == BIRTH + timedelta(days=1) and end.note == ""


def test_running_out_of_energy_forces_sleep(make_body, clock):
    def expensive(_messages):  # 50k output tokens = $2.00 a call
        return msg([tool_use("t", "shell", {"command": "true"})], "tool_use", inp=0, out=50_000)

    body = make_body(FakeModel(expensive, clock))
    end = run_session(body, 1, WAKE)
    assert end.how == "exhausted"
    assert end.wake == BIRTH + timedelta(days=1)
    assert "ran out of energy" in end.note
    assert 15.0 <= body.ledger.total <= 17.0  # $10 + $5 borrowed, plus at most one call of overshoot


def test_refusal_ends_the_session_with_a_note(make_body, clock):
    refusal = msg([], "refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": "declined"})
    body = make_body(FakeModel([refusal], clock))
    end = run_session(body, 1, WAKE)
    assert end.how == "refusal" and "safety filter" in end.note
    assert end.wake == clock.now() + timedelta(minutes=30)


def test_pause_turn_is_sent_straight_back(make_body, clock):
    paused = msg([{"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "x"}}],
                 "pause_turn")
    model = FakeModel([paused, msg([text("done")])], clock)
    end = run_session(make_body(model), 1, WAKE)
    assert end.how == "stopped"
    assert [m["role"] for m in model.calls[1]["messages"]] == ["user", "assistant"]  # no user turn added


def test_two_tools_in_one_turn_get_one_result_message(make_body, clock):
    model = FakeModel(
        [
            msg([tool_use("a", "shell", {"command": "echo one"}), tool_use("b", "shell", {"command": "echo two"})], "tool_use"),
            msg([tool_use("c", "sleep", {})], "tool_use"),
        ],
        clock,
    )
    end = run_session(make_body(model), 1, WAKE)
    results = model.calls[1]["messages"][2]["content"]
    assert [r["tool_use_id"] for r in results] == ["a", "b"]
    assert end.how == "sleep" and end.wake == BIRTH + timedelta(days=1)


def test_bad_sleep_time_is_explained_and_the_session_goes_on(make_body, clock):
    model = FakeModel(
        [
            msg([tool_use("s1", "sleep", {"wake_at": "next tuesday"})], "tool_use"),
            msg([tool_use("s2", "sleep", {"wake_at": "2026-12-18 06:15"})], "tool_use"),
        ],
        clock,
    )
    end = run_session(make_body(model), 1, WAKE)
    err = model.calls[1]["messages"][2]["content"][0]
    assert err["is_error"] is True and "2026-12-20 09:30" in err["content"]
    assert end.how == "sleep" and end.wake.isoformat() == "2026-12-18T06:15:00-05:00"


def test_lifespan_ending_mid_session_stops_it(make_body, clock, tmp_path):
    path = tmp_path / "end.json"
    lifespan.set_end(path, BIRTH - timedelta(days=9), 6)  # already over
    model = FakeModel([msg([text("hello")])], clock)
    end = run_session(make_body(model, lifespan=Lifespan(path)), 1, WAKE)
    assert end.how == "lifespan" and end.run_over and model.calls == []


def test_total_cap_ends_the_run(make_body, clock, cfg):
    small = dataclasses.replace(cfg, total_cap_usd=0.01)
    model = FakeModel([msg([tool_use("t", "shell", {"command": "true"})], "tool_use"), msg([text("more")])], clock)
    end = run_session(make_body(model, config=small), 1, WAKE)
    assert end.how == "cap" and end.run_over and len(model.calls) == 1


def test_transient_api_trouble_is_waited_out(make_body, clock):
    model = FakeModel([ModelTransient("overloaded"), ModelTransient("overloaded"), msg([text("ok")])], clock,
                      seconds_per_call=0)
    end = run_session(make_body(model), 1, WAKE)
    assert end.how == "stopped" and clock.now() == BIRTH + timedelta(seconds=240)


def test_endless_api_trouble_gives_up_for_half_an_hour(make_body, clock):
    model = FakeModel(lambda _m: ModelTransient("down"), clock, seconds_per_call=0)
    end = run_session(make_body(model), 1, WAKE)
    assert end.how == "api_error" and "technical fault" in end.note
    assert end.wake == clock.now() + timedelta(minutes=30)


def test_rejected_request_and_spend_limit_and_fatal(make_body, clock):
    end = run_session(make_body(FakeModel([ModelBadRequest("400")], clock)), 1, WAKE)
    assert end.how == "api_error" and not end.run_over
    end = run_session(make_body(FakeModel([ModelSpendLimit("limit")], clock)), 2, WAKE)
    assert end.how == "spend_limit" and end.run_over
    with pytest.raises(ModelFatal):
        run_session(make_body(FakeModel([ModelFatal("bad key")], clock)), 3, WAKE)


def test_reply_cut_off_by_length(make_body, clock):
    end = run_session(make_body(FakeModel([msg([text("long...")], "max_tokens")], clock)), 1, WAKE)
    assert end.how == "cut_off" and "length limit" in end.note


def test_wake_message(make_body, clock):
    body = make_body(FakeModel([]))
    assert wake_message(body, BIRTH, []) == WAKE
    with_note = wake_message(body, BIRTH, ["replies.md has changed since you last slept."])
    assert with_note.splitlines()[-1] == "replies.md has changed since you last slept."
