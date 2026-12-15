"""The dashboard page (README.md at the top of the archive)."""

import json
import os
import re

from conftest import BIRTH, TZ, FakeModel, msg, tool_use
from keeper.clock import FakeClock
from keeper.config import Config
from keeper.dashboard import render
from keeper.main import EXIT_NEEDS_A_PERSON, cmd_init, run_loop
from keeper.model import ModelFatal
from keeper.sandbox import LocalSandbox

STATUS = {
    "state": "running", "ended": None, "born": "2026-12-18T08:00-05:00", "ends": "2026-12-24T16:40-05:00",
    "sessions": 12, "energy_day": 3, "energy_left_today_usd": 6.2, "total_spent_usd": 23.4,
    "next_wake": "2026-12-20T14:30-05:00", "requests_changed_session": 11, "replies_delivered_session": 9,
    "reply_waiting": False, "updated": "2026-12-20T11:05-05:00",
}
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40


def archive_with(tmp_path, requests=None, files=()):
    (tmp_path / "home").mkdir()
    (tmp_path / "logs").mkdir()
    if requests is not None:
        (tmp_path / "home" / "requests.md").write_text(requests)
    for age, (name, body) in enumerate(files):  # listed newest first
        target = tmp_path / "home" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body if isinstance(body, bytes) else body.encode())
        stamp = 1_797_700_000 - age * 3600
        os.utime(target, (stamp, stamp))
    (tmp_path / "logs" / "timeline.md").write_text(
        "# Timeline\n\nOne line per session.\n\n"
        "- Session 11: Sat Dec 19, 20:10 to 20:44, $1.32, 9 calls, ended by sleep; wake set for Sun Dec 20, 09:00.\n"
        "- Session 12: Sun Dec 20, 09:00 to 11:05, $2.10, 14 calls, ended by sleep; wake set for Sun Dec 20, 14:30.\n")
    return tmp_path


def test_a_running_resident_with_a_new_request(tmp_path):
    archive = archive_with(tmp_path, "Could I have a way to play music?\n\nAlso: who reads this?",
                           [("garden/plan.md", "x" * 2048), ("diary.txt", "day 1")])
    page = render(STATUS, archive, TZ, 10.0, 96.0)
    assert "**Asleep.** It wakes Sun Dec 20, 14:30." in page
    assert "$6.20 of $10.00 left" in page and "$23.40 of $96.00" in page
    assert "| Ends | Thu Dec 24, 16:40 (it can't see this) |" in page
    assert "**New since your last reply** (changed in session 11)." in page
    assert "> Could I have a way to play music?" in page and "> Also: who reads this?" in page
    assert "[from-human/replies.md](from-human/replies.md)" in page
    # newest session first, each linked to its transcript
    assert page.index("[Session 12](logs/session-0012.md)") < page.index("[Session 11](logs/session-0011.md)")
    assert "- [garden/plan\\.md](home/garden/plan.md)" in page and "- [diary\\.txt](home/diary.txt)" in page
    assert "2 KB" in page


def test_other_request_states(tmp_path):
    archive = archive_with(tmp_path, "A request.")
    assert "No change since your last reply" in render({**STATUS, "replies_delivered_session": 12}, archive, TZ, 10, 96)
    assert "**Your reply is waiting.**" in render({**STATUS, "reply_waiting": True}, archive, TZ, 10, 96)
    (archive / "home" / "requests.md").unlink()
    assert "Nothing yet." in render(STATUS, archive, TZ, 10, 96)


def test_borrowing_and_the_end(tmp_path):
    archive = archive_with(tmp_path)
    page = render({**STATUS, "energy_left_today_usd": -2.5}, archive, TZ, 10, 96)
    assert "$0.00 of $10.00 left ($2.50 borrowed from tomorrow)" in page
    ended = {**STATUS, "state": "ended", "ends": None, "next_wake": None,
             "ended": {"at": "2026-12-24T16:40:10-05:00", "reason": "lifespan"}}
    page = render(ended, archive, TZ, 10, 96)
    assert "**The run is over.** It ended Thu Dec 24, 16:40 (lifespan)." in page
    assert "Energy today" not in page and "| Ends |" not in page


def test_pictures_and_writing_are_shown_on_the_page(tmp_path):
    poem = "The window\n  is small.\n\nI looked anyway."
    archive = archive_with(tmp_path, "A request.", [
        ("art/first drawing.png", PNG),
        ("poems/window.txt", poem),
        ("notes.md", "\n".join(f"line {n}" for n in range(40))),
        ("tool.py", "print('hi')"),
        (".cache/scratch.txt", "not shown"),
    ])
    page = render(STATUS, archive, TZ, 10, 96)
    made = page[page.index("## What it has made"):page.index("## Latest sessions")]
    # the picture is shown as a picture, with a link that survives the space in its name
    assert "![art/first drawing\\.png](home/art/first%20drawing.png)" in made
    # the poem keeps its line breaks and its indent
    assert "> The window\\\n> &nbsp;&nbsp;is small\\.\n>\n> I looked anyway\\." in made
    # long writing is cut, with a link to the rest
    assert "> line 15" in made and "line 16" not in made and "[Read the rest](home/notes.md)" in made
    # newest first; its requests, code and hidden files are not in this section
    assert made.index("first drawing") < made.index("window\\.txt") < made.index("notes\\.md")
    assert "A request" not in made and "tool" not in made and "scratch" not in made
    # but every file is in the full list
    everything = page[page.index("## Everything in its folder"):]
    assert "[tool\\.py](home/tool.py)" in everything and "scratch" in everything


def test_nothing_it_writes_can_become_markup(tmp_path):
    sneaky = ("![x](https://example.com/a.png?d=1)\n<img src=x>\n# Where things stand\n"
              "**Asleep.** | Ends | [click](https://example.com)\n```\n---")
    archive = archive_with(tmp_path, sneaky, [("p.md", sneaky), ("a](b).png", PNG)])
    page = render(STATUS, archive, TZ, 10, 96)
    assert "![x](" not in page and "[click](" not in page
    assert not re.search(r"(?<!\\)<img", page) and not re.search(r"(?<!\\)\[click", page)
    assert len(re.findall(r"^# Where things stand", page, re.M)) == 1 and page.count("\n**Asleep.**") == 1
    assert "\n```" not in page and "\n---\n" not in page.replace("| --- | --- |", "")
    assert "\\!\\[x\\]\\(https://example\\.com/a\\.png?d\\=1\\)" in page
    assert "![a\\]\\(b\\)\\.png](home/a%5D%28b%29.png)" in page


def test_the_keeper_writes_the_dashboard_and_tracks_requests_and_replies(tmp_path):
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"))
    clock = FakeClock(BIRTH)
    assert cmd_init(cfg, None, clock) == 0
    box = LocalSandbox(cfg.home_dir)
    readme = cfg.archive_dir / "README.md"
    seen = []

    def script(messages):
        wakes = [c for c in model.calls if len(c["messages"]) == 1]
        n = len(wakes)
        if len(messages) > 1:  # after its one action, it sleeps for an hour
            seen.append(readme.read_text() if readme.exists() else "")
            return msg([tool_use(f"s{n}", "sleep", {"wake_in_minutes": 60})], "tool_use")
        if n == 2:  # in session 2 it writes a request
            return msg([tool_use("w", "write_file", {"path": "requests.md", "content": "May I have a dictionary?"})], "tool_use")
        if n == 3:  # during session 3, the human writes a reply in the repo
            (cfg.archive_dir / "from-human" / "replies.md").write_text("Yes. It will be in your folder tomorrow.")
        if n == 5:
            return ModelFatal("stop the test here")
        return msg([tool_use(f"e{n}", "shell", {"command": "true"})], "tool_use")

    model = FakeModel(script, clock)
    assert run_loop(cfg, clock, model, box) == EXIT_NEEDS_A_PERSON

    after_1, after_2, after_3, after_4 = (seen[1], seen[2], seen[3], readme.read_text())
    assert "Nothing yet." in after_1 and "[Session 1](logs/session-0001.md)" in after_1
    assert "**New since your last reply** (changed in session 2)." in after_2 and "> May I have a dictionary?" in after_2
    assert "**Your reply is waiting.**" in after_3  # written during session 3, not yet delivered
    assert "No change since your last reply" in after_4  # delivered at the wake-up of session 4
    status = json.loads((cfg.archive_dir / "status.json").read_text())
    assert status["requests_changed_session"] == 2 and status["replies_delivered_session"] == 4
    assert "delivered_reply_hash" not in status
    wake_4 = [c for c in model.calls if len(c["messages"]) == 1][3]["messages"][0]["content"]
    assert "replies.md has changed since you last slept." in wake_4
    # nothing about the dashboard, the end time or the human's files ever lands in its folder
    assert sorted(p.name for p in cfg.home_dir.iterdir()) == ["replies.md", "requests.md"]
