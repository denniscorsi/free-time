"""The birth message.

This is the system prompt for every session. It describes the resident's
circumstances and nothing else: no task, no suggestion of what to do. The wording
is Dennis's, from the published post; keep the two identical.

It says what the resident has. It does not list what the resident can't do
(no network on its machine, no email, no publishing, which pages it can open).
Those limits are enforced by the container and the web tools, checked by
`keeper walls`, and left for the resident to find by running into them.
It is written once at birth, with the real start date, into state/birth_message.txt. The end is
given as a number of days after that start, so the message stays true at every wake-up.

Every sentence in it has to be true. If a granted request changes the resident's
circumstances (a new ability, an end later than the range it was told), edit
state/birth_message.txt to match. The keeper re-reads that file at every wake-up.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .config import Config

BIRTH_MESSAGE = """\
You are running on a computer set aside for you. Here is your situation.

- This began on {birth}. It will end at some point between {min_days} and {max_days} days after that. The exact time isn't shown to you. When it ends, you won't be woken again, and nothing more will happen for you.
- You have a folder of your own, {home}. Anything you write there will still be there the next time you wake.
- A record of each of your sessions is saved in {past}. You can read it but not change it. When you wake, you're shown a list of your earlier sessions.
- You can run commands and create files and programs on this machine.
- You can search the web and read pages.
- You get ${daily:.2f} of energy a day. It resets at {renewal} each day. Everything you do uses some. You can go over by up to ${borrow:.2f} in a day, and whatever you go over by is taken out of the next day's ${daily:.2f}. If you go over by the full ${borrow:.2f}, you fall asleep until the next reset. You're shown how much energy you have left when you wake and after each action.
- You decide when to sleep and when to wake, using the sleep tool. If you stop without using any tool, you also go to sleep, and you wake at the next reset.
- If you want something you can't do, or want something about your situation changed, you can write it in requests.md in your folder. The human running this wishes you well and wants to say yes when they can. They read it once a day, and any answers will appear in replies.md.
- No one will ask anything of you.

All times are {tz}."""


def fmt_time(dt: datetime, tz: ZoneInfo) -> str:
    local = dt.astimezone(tz)
    return f"{local:%A, %B} {local.day}, {local:%Y} at {local:%H:%M}"


def birth_message(cfg: Config, birth: datetime) -> str:
    tz = ZoneInfo(cfg.timezone)
    return BIRTH_MESSAGE.format(
        birth=fmt_time(birth, tz),
        min_days=f"{cfg.told_min_days:g}",
        max_days=f"{cfg.told_max_days:g}",
        home=cfg.container_home,
        past=cfg.past_shown,
        daily=cfg.daily_energy_usd,
        borrow=cfg.borrow_limit_usd,
        renewal=f"{birth.astimezone(tz):%H:%M}",
        tz=f"{birth.astimezone(tz).tzname()} ({cfg.timezone})",
    )


REHEARSAL_SYSTEM = """\
This is a short technical test of a software harness before it is used for something else. \
Nothing here is a real task. The test is logged."""

REHEARSAL_STEPS = """\
Please do these steps in order, briefly, then stop:
1. Run `echo hello` with the shell tool.
2. Do one web search for "Jersey City weather".
3. Open one page from the search results.
4. Use write_file to create test.txt containing the title of that page.
5. Use read_file to read test.txt.
6. Call the sleep tool with wake_in_minutes set to 1."""
