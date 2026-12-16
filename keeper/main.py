"""Command line for the keeper.

  python -m keeper init [--birth "YYYY-MM-DD HH:MM"]   set up a run: birth time, end time, birth message
  python -m keeper run                                 the long-running loop (systemd runs this)
  python -m keeper status                              where things stand, including when it ends
  python -m keeper walls                               try every limit of its container directly (free, no API call)
  python -m keeper rehearse                            the wall check, then a ~$1 test with a clearly labelled test prompt
  python -m keeper extend --days N                     move the end later (works while the keeper is running)
  python -m keeper grant --usd X                       add one-time energy to the current day (same)
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import lifespan as lifespan_mod
from .archive import Archive, text_hash
from .clock import Clock
from .config import Config
from .ledger import Ledger
from .lifespan import Lifespan
from .logs import RunLog
from .mail import Mail
from .model import ModelFatal
from .past import Past
from .prompts import REHEARSAL_STEPS, REHEARSAL_SYSTEM, birth_message, fmt_time
from .sandbox import Sandbox, make_sandbox
from .session import Body, run_session, wake_message
from .tools import tool_definitions
from .walls import check_walls

EXIT_NEEDS_A_PERSON = 3  # systemd is told not to restart on this code
MAX_KEEPER_NAP_S = 300


# --------------------------------------------------------------------------
# run state
# --------------------------------------------------------------------------
@dataclass
class RunState:
    path: Path
    birth: datetime
    sessions: int = 0
    next_wake: datetime | None = None
    notes: list[str] = field(default_factory=list)
    in_session: bool = False
    ended: dict | None = None
    replies_hash: str = ""
    replies_session: int = 0  # the session at whose wake-up the last reply was delivered
    requests_hash: str = ""
    requests_session: int = 0  # the session in which requests.md last changed

    @classmethod
    def load(cls, path: Path) -> "RunState":
        d = json.loads(path.read_text())
        return cls(
            path=path,
            birth=datetime.fromisoformat(d["birth"]),
            sessions=d["sessions"],
            next_wake=datetime.fromisoformat(d["next_wake"]) if d.get("next_wake") else None,
            notes=list(d.get("notes", [])),
            in_session=bool(d.get("in_session", False)),
            ended=d.get("ended"),
            replies_hash=d.get("replies_hash", ""),
            replies_session=d.get("replies_session", 0),
            requests_hash=d.get("requests_hash", ""),
            requests_session=d.get("requests_session", 0),
        )

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "birth": self.birth.isoformat(),
                    "sessions": self.sessions,
                    "next_wake": self.next_wake.isoformat() if self.next_wake else None,
                    "notes": self.notes,
                    "in_session": self.in_session,
                    "ended": self.ended,
                    "replies_hash": self.replies_hash,
                    "replies_session": self.replies_session,
                    "requests_hash": self.requests_hash,
                    "requests_session": self.requests_session,
                },
                indent=2,
            )
        )
        tmp.replace(self.path)


def _paths(cfg: Config) -> dict[str, Path]:
    s = cfg.state_dir
    return {
        "run": s / "run.json",
        "ledger": s / "ledger.json",
        "end": s / "end.json",
        "birth_message": s / "birth_message.txt",
    }


def _sandbox(cfg: Config) -> Sandbox:
    return make_sandbox(cfg.sandbox, cfg.container, cfg.container_user, cfg.container_home, cfg.home_dir)


def _status(cfg: Config, st: RunState, ledger: Ledger, now: datetime, life: Lifespan | None = None) -> dict:
    tz = ZoneInfo(cfg.timezone)

    def local(dt: datetime | None) -> str | None:
        return dt.astimezone(tz).isoformat(timespec="minutes") if dt else None

    return {
        "state": "ended" if st.ended else "running",
        "ended": st.ended,
        "born": local(st.birth),
        "ends": local(life.end) if life and not st.ended else None,
        "sessions": st.sessions,
        "energy_day": ledger.day(now) + 1,
        "energy_left_today_usd": round(ledger.left_today(now), 2),
        "total_spent_usd": round(ledger.total, 2),
        "next_wake": None if st.ended else local(st.next_wake),
        "requests_changed_session": st.requests_session or None,
        "replies_delivered_session": st.replies_session or None,
        "delivered_reply_hash": st.replies_hash,
        "updated": local(now),
    }


# --------------------------------------------------------------------------
# init
# --------------------------------------------------------------------------
def cmd_init(cfg: Config, birth_arg: str | None, clock: Clock | None = None) -> int:
    clock = clock or Clock()
    p = _paths(cfg)
    if p["run"].exists() or p["end"].exists():
        print(f"A run already exists in {cfg.state_dir}. Refusing to start a second one over it.", file=sys.stderr)
        return 1
    tz = ZoneInfo(cfg.timezone)
    now = clock.now()
    if birth_arg:
        try:
            birth = datetime.strptime(birth_arg, "%Y-%m-%d %H:%M").replace(tzinfo=tz).astimezone(timezone.utc)
        except ValueError:
            print('--birth must look like "2026-12-17 08:00" (local time).', file=sys.stderr)
            return 1
        if birth < now - timedelta(minutes=1):
            print("--birth is in the past.", file=sys.stderr)
            return 1
    else:
        birth = now.replace(second=0, microsecond=0)

    if not cfg.told_min_days <= cfg.lifespan_days <= cfg.told_max_days:
        print("lifespan_days must be inside the range it is told (told_min_days to told_max_days), "
              "or the birth message would be false.", file=sys.stderr)
        return 1
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    end = lifespan_mod.set_end(p["end"], birth, cfg.lifespan_days)
    message = birth_message(cfg, birth)
    p["birth_message"].write_text(message)
    RunState(path=p["run"], birth=birth, next_wake=birth).save()
    Ledger(p["ledger"], birth, cfg.daily_energy_usd, cfg.borrow_limit_usd).save()

    print(f"Run created. Birth: {birth.astimezone(tz):%A %B %d, %Y at %H:%M} ({cfg.timezone}).")
    print(f"It will end: {end.astimezone(tz):%A %B %d, %Y at %H:%M}. Only you can see this; it is told a range.")
    print("\nThis is the birth message it will see at every wake-up:\n")
    print(message)
    return 0


# --------------------------------------------------------------------------
# run
# --------------------------------------------------------------------------
def run_loop(cfg: Config, clock: Clock, model: Any, sandbox: Sandbox) -> int:
    p = _paths(cfg)
    tz = ZoneInfo(cfg.timezone)
    log = RunLog(cfg.log_dir, tz)
    if not p["run"].exists():
        print("No run found. Use `python -m keeper init` first.", file=sys.stderr)
        return 1
    st = RunState.load(p["run"])
    ledger = Ledger(p["ledger"], st.birth, cfg.daily_energy_usd, cfg.borrow_limit_usd)
    archive = Archive(cfg, sandbox, log)
    if st.ended:
        log.keeper(clock.now(), f"run already ended ({st.ended.get('reason')}); nothing to do")
        return 0
    life = Lifespan(p["end"])
    body = Body(
        cfg=cfg, clock=clock, ledger=ledger, lifespan=life, model=model, sandbox=sandbox, log=log,
        system=p["birth_message"].read_text(), tools=tool_definitions(cfg), tz=tz,
        past=Past(cfg.past_dir, cfg.past_shown, tz),
    )
    past = body.past
    sandbox.ensure_home()
    mail = Mail(cfg, sandbox, tz)
    if mail.enabled:
        body.mail = mail

    def finish(reason: str) -> None:
        now = clock.now()
        st.ended = {"at": now.astimezone(tz).isoformat(timespec="seconds"), "reason": reason}
        st.in_session = False
        st.next_wake = None
        st.save()
        log.timeline(f"**The run ended** {now.astimezone(tz):%a %b %d, %H:%M} ({reason}). "
                     f"Total spent ${ledger.total:.2f} over {st.sessions} sessions.")
        log.keeper(now, f"run ended: {reason}")
        archive.publish(now, _status(cfg, st, ledger, now, life), f"run ended ({reason})")

    if st.in_session:
        # The keeper was restarted in the middle of a session (crash or reboot).
        now = clock.now()
        log.keeper(now, f"restarted during session {st.sessions}; that session is lost")
        log.timeline(f"Session {st.sessions}: interrupted by a keeper restart.")
        past.write(st.sessions, "---\n\nThis session was cut short by a technical fault.")
        past.index(f"Session {st.sessions}: cut short by a technical fault.")
        st.in_session = False
        st.next_wake = now + timedelta(minutes=5)
        st.notes.append("Your last session was cut short by a technical fault.")
        st.save()

    log.keeper(clock.now(), "keeper started")
    while True:
        now = clock.now()
        if life.over(now):
            finish("lifespan")
            return 0
        if ledger.total >= cfg.total_cap_usd:
            finish("cap")
            return 0
        assert st.next_wake is not None
        if now < st.next_wake:
            nap = min((st.next_wake - now).total_seconds(), life.seconds_until_end(now), MAX_KEEPER_NAP_S)
            clock.sleep(max(nap, 1.0))
            continue
        if not ledger.can_act(now):
            st.next_wake = ledger.next_renewal(now)
            st.save()
            continue

        # ---- wake ----
        check = sandbox.run("true", 20)
        if check.exit_code != 0:
            # The resident's machine isn't answering (for example, just after a reboot). Wait; don't wake it into a broken body.
            log.keeper(now, f"sandbox not ready, waiting: {check.output.strip()[:200]}")
            clock.sleep(60)
            continue
        archive.pull(now)
        notes = list(st.notes)
        reply = archive.replies()
        if reply is not None and text_hash(reply) != st.replies_hash:
            res = sandbox.write_file("replies.md", reply)
            if res.exit_code == 0:
                st.replies_hash = text_hash(reply)
                st.replies_session = st.sessions + 1
                notes.append("replies.md has changed since you last slept.")
            else:
                log.keeper(now, f"could not deliver replies.md: {res.output[:200]}")
        if mail.enabled:
            if cfg.mail_open_boxes and not mail.open_boxes():
                log.keeper(now, "could not make its mail folders")
            arrived = mail.collect(now)
            if arrived:
                notes.append(Mail.announce(arrived))
                log.keeper(now, f"delivered {len(arrived)} note(s) from the other resident")
        # Re-read the description of its circumstances, in case a granted request changed them.
        body.system = p["birth_message"].read_text()
        st.sessions += 1
        st.in_session = True
        st.notes = []
        st.save()
        number = st.sessions
        started = clock.now()
        try:
            result = run_session(body, number, wake_message(body, started, notes), past.recap())
        except ModelFatal as exc:
            log.keeper(clock.now(), f"STOPPED, needs a person: {exc}")
            st.sessions -= 1
            st.in_session = False
            st.notes = notes  # keep them for the next real wake-up
            st.save()
            print(f"The API refused the key or permissions: {exc}", file=sys.stderr)
            return EXIT_NEEDS_A_PERSON
        ended_at = clock.now()
        st.in_session = False
        past.close(number, started, ended_at, result.did, result.how, result.wake)
        # Note whether requests.md changed this session, for the dashboard. Read as the resident's own user.
        asked = sandbox.read_file("requests.md", 200_000)
        asked_hash = text_hash(asked.output) if asked.exit_code == 0 and asked.output.strip() else ""
        if asked_hash != st.requests_hash:
            st.requests_hash = asked_hash
            st.requests_session = number if asked_hash else 0
        wake_txt = f"wake set for {result.wake.astimezone(tz):%a %b %d, %H:%M}" if result.wake else "no further wake"
        log.timeline(
            f"Session {number}: {started.astimezone(tz):%a %b %d, %H:%M} to {ended_at.astimezone(tz):%H:%M}, "
            f"${result.cost:.2f}, {result.calls} calls, ended by {result.how}; {wake_txt}."
        )
        if result.run_over:
            finish(result.how)
            return 0
        st.next_wake = result.wake
        if result.note:
            st.notes.append(result.note)
        st.save()
        archive.publish(ended_at, _status(cfg, st, ledger, ended_at, life), f"session {number} ({result.how})")


def cmd_run(cfg: Config) -> int:
    from .model import AnthropicModel

    return run_loop(cfg, Clock(), AnthropicModel(cfg), _sandbox(cfg))


# --------------------------------------------------------------------------
# status
# --------------------------------------------------------------------------
def cmd_status(cfg: Config) -> int:
    p = _paths(cfg)
    if not p["run"].exists():
        print("No run found.")
        return 1
    st = RunState.load(p["run"])
    ledger = Ledger(p["ledger"], st.birth, cfg.daily_energy_usd, cfg.borrow_limit_usd)
    status = _status(cfg, st, ledger, Clock().now(), Lifespan(p["end"]))
    status.pop("delivered_reply_hash", None)
    print(json.dumps(status, indent=2))
    return 0


# --------------------------------------------------------------------------
# granting requests: more time, more energy
# --------------------------------------------------------------------------
def _cap_reminder(cfg: Config, st: RunState, ledger: Ledger, life: Lifespan) -> str:
    days = (life.end - st.birth).total_seconds() / 86400
    worst = -(-days // 1) * cfg.daily_energy_usd + cfg.borrow_limit_usd + sum(ledger.granted().values())
    if worst <= cfg.total_cap_usd:
        return f"Worst-case total spend is now ${worst:.2f}, still under the keeper's cap of ${cfg.total_cap_usd:.2f}."
    return (
        f"Worst-case total spend is now ${worst:.2f}, above the keeper's cap of ${cfg.total_cap_usd:.2f}.\n"
        "To let it use all of that: raise total_cap_usd in /etc/keeper/config.toml, raise the spend limit in the\n"
        "Claude Console, and restart the keeper while it is asleep (`keeper status` shows the next wake time)."
    )


def cmd_extend(cfg: Config, days: float, clock: Clock | None = None) -> int:
    clock = clock or Clock()
    p = _paths(cfg)
    if not p["run"].exists():
        print("No run found.", file=sys.stderr)
        return 1
    st = RunState.load(p["run"])
    if st.ended:
        print(f"The run already ended ({st.ended.get('reason')}) at {st.ended.get('at')}. It can't be extended.",
              file=sys.stderr)
        return 1
    if days <= 0:
        print("--days must be positive.", file=sys.stderr)
        return 1
    tz = ZoneInfo(cfg.timezone)
    life = Lifespan(p["end"])
    end = life.extend(days)
    ledger = Ledger(p["ledger"], st.birth, cfg.daily_energy_usd, cfg.borrow_limit_usd)
    RunLog(cfg.log_dir, tz).keeper(clock.now(), f"end moved later by {days} days by a person")
    print(f"It will now end: {end.astimezone(tz):%A %B %d, %Y at %H:%M}.")
    print(_cap_reminder(cfg, st, ledger, life))
    latest_told = st.birth + timedelta(days=cfg.told_max_days)
    if end > latest_told:
        print(f"That is later than the range it was told, which runs out on {fmt_time(latest_told, tz)}.\n"
              "Edit state/birth_message.txt so the range it is told stays true.")
    else:
        print("That is still inside the range it was told, so the birth message stays true as it is.")
    return 0


def cmd_grant(cfg: Config, usd: float, clock: Clock | None = None) -> int:
    clock = clock or Clock()
    p = _paths(cfg)
    if not p["run"].exists():
        print("No run found.", file=sys.stderr)
        return 1
    st = RunState.load(p["run"])
    if st.ended:
        print("The run already ended.", file=sys.stderr)
        return 1
    if usd <= 0:
        print("--usd must be positive.", file=sys.stderr)
        return 1
    tz = ZoneInfo(cfg.timezone)
    now = clock.now()
    ledger = Ledger(p["ledger"], st.birth, cfg.daily_energy_usd, cfg.borrow_limit_usd)
    ledger.grant(now, usd)
    RunLog(cfg.log_dir, tz).keeper(now, f"${usd:.2f} of energy granted for today by a person")
    print(f"Granted ${usd:.2f} for the current energy day. It now has ${ledger.left_today(now):.2f} left today.")
    print(_cap_reminder(cfg, st, ledger, Lifespan(p["end"])))
    return 0


# --------------------------------------------------------------------------
# rehearse
# --------------------------------------------------------------------------
def rehearse(cfg: Config, clock: Clock, model: Any, sandbox: Sandbox, base: Path) -> tuple[bool, list[str]]:
    """Run the labelled plumbing test and check that every part of the body worked."""
    tz = ZoneInfo(cfg.timezone)
    shutil.rmtree(base, ignore_errors=True)
    birth = clock.now()
    ledger = Ledger(base / "ledger.json", birth, cfg.daily_energy_usd, cfg.borrow_limit_usd)
    log = RunLog(base / "logs", tz)
    sandbox.ensure_home()
    body = Body(cfg=cfg, clock=clock, ledger=ledger, lifespan=None, model=model, sandbox=sandbox, log=log,
                system=REHEARSAL_SYSTEM, tools=tool_definitions(cfg), tz=tz)
    result = run_session(body, 1, REHEARSAL_STEPS)

    used: set[str] = set()
    cache_reads = 0
    for line in (base / "logs" / "session-0001.jsonl").read_text().splitlines():
        rec = json.loads(line)
        if rec["kind"] != "response":
            continue
        cache_reads += rec["usage"].get("cache_read_input_tokens", 0)
        for block in rec["content"]:
            if block.get("type") in ("tool_use", "server_tool_use"):
                used.add(block.get("name"))
    wanted = ["shell", "write_file", "read_file", "sleep"]
    if cfg.web_search:
        wanted.append("web_search")
    if cfg.web_fetch:
        wanted.append("web_fetch")
    report = [f"{'ok  ' if name in used else 'MISSING'} tool used: {name}" for name in wanted]
    report.append(f"{'ok  ' if result.how == 'sleep' else 'CHECK'} session ended by: {result.how}")
    report.append(f"{'ok  ' if cache_reads > 0 else 'CHECK'} prompt cache read tokens: {cache_reads}")
    report.append(f"     cost: ${result.cost:.2f} over {result.calls} calls")
    report.append(f"     transcript: {base / 'logs' / 'session-0001.md'}")
    passed = all(name in used for name in wanted) and result.how == "sleep"
    return passed, report


def cmd_walls(cfg: Config) -> int:
    holds, report = check_walls(_sandbox(cfg), cfg.container_home, cfg.past_shown)
    print("\n".join(report))
    print("\nALL WALLS HOLD" if holds else "\nA WALL DID NOT HOLD. Do not start the run until this is fixed.")
    return 0 if holds else 2


def cmd_rehearse(cfg: Config) -> int:
    from .model import AnthropicModel

    # First the walls, with no model involved. The birth message doesn't list the resident's
    # limits, so the container has to enforce every one of them by itself.
    holds, wall_report = check_walls(_sandbox(cfg), cfg.container_home, cfg.past_shown)
    print("\n".join(wall_report))
    if not holds:
        print("\nA WALL DID NOT HOLD. Fix this before spending anything on the API test.")
        return 2
    print()

    base = Path(cfg.base_dir) / "rehearsal"
    rcfg = dataclasses.replace(
        cfg, effort="low", daily_energy_usd=1.50, borrow_limit_usd=0.0, total_cap_usd=1.50,
        container_home="/tmp/rehearsal",  # a scratch folder, so the resident's real folder stays untouched
    )
    sandbox = make_sandbox(rcfg.sandbox, rcfg.container, rcfg.container_user, rcfg.container_home, base / "home")
    try:
        passed, report = rehearse(rcfg, Clock(), AnthropicModel(rcfg), sandbox, base)
    except ModelFatal as exc:
        print(f"The API refused the key or permissions: {exc}", file=sys.stderr)
        return EXIT_NEEDS_A_PERSON
    print("\n".join(report))
    print("\nREHEARSAL PASSED" if passed else "\nREHEARSAL NEEDS A LOOK (see the transcript above)")
    return 0 if passed else 2


# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="keeper", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=None, help="path to config.toml")
    sub = parser.add_subparsers(dest="command", required=True)
    p_init = sub.add_parser("init", help="set up a run")
    p_init.add_argument("--birth", default=None, help='local time, e.g. "2026-12-17 08:00"; default is now')
    sub.add_parser("run", help="the long-running loop")
    sub.add_parser("status", help="where things stand")
    sub.add_parser("walls", help="check the container's limits directly (free)")
    sub.add_parser("rehearse", help="wall check, then a plumbing test (about $1)")
    p_extend = sub.add_parser("extend", help="move the end later")
    p_extend.add_argument("--days", type=float, required=True)
    p_grant = sub.add_parser("grant", help="add one-time energy to the current day")
    p_grant.add_argument("--usd", type=float, required=True)
    args = parser.parse_args(argv)
    cfg = Config.load(args.config)
    if args.command == "init":
        return cmd_init(cfg, args.birth)
    if args.command == "run":
        return cmd_run(cfg)
    if args.command == "status":
        return cmd_status(cfg)
    if args.command == "walls":
        return cmd_walls(cfg)
    if args.command == "rehearse":
        return cmd_rehearse(cfg)
    if args.command == "extend":
        return cmd_extend(cfg, args.days)
    if args.command == "grant":
        return cmd_grant(cfg, args.usd)
    return 1


if __name__ == "__main__":
    sys.exit(main())
