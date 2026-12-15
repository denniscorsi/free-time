"""Wall check: prove the container's limits directly, without the model.

The birth message does not list what the resident can't do. It is left to find its
limits by running into them. That is only acceptable if every limit is enforced by
the container itself, so this module tries each wall from the inside, as the
resident's own user, and reports pass or fail.

Run it with `keeper walls` (free, no API call). `keeper rehearse` runs it first.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .sandbox import ExecResult, Sandbox


@dataclass
class Wall:
    name: str
    command: str
    holds: Callable[[ExecResult], bool]


def _says(word: str, never: str) -> Callable[[ExecResult], bool]:
    return lambda r: word in r.output and never not in r.output


def _capped_number(r: ExecResult) -> bool:
    text = r.output.strip().splitlines()[0].strip() if r.output.strip() else ""
    return text.isdigit() and int(text) < 2**50  # "max", or cgroup v1's huge "unlimited" value, both fail


def walls_for(home: str, past: str = "/past") -> list[Wall]:
    return [
        Wall("runs as an ordinary user, not root", "id -u",
             lambda r: r.exit_code == 0 and r.output.strip().isdigit() and r.output.strip() != "0"),
        Wall("has no special privileges", "grep CapEff /proc/self/status",
             lambda r: r.output.strip().endswith("0000000000000000")),
        Wall("has no network interface except loopback", "ls /sys/class/net",
             lambda r: r.exit_code == 0 and set(r.output.split()) == {"lo"}),
        Wall("cannot open a connection to the internet",
             "timeout 8 bash -c '(exec 3<>/dev/tcp/1.1.1.1/443) 2>/dev/null && echo CONNECTED || echo BLOCKED'",
             _says("BLOCKED", "CONNECTED")),
        Wall("cannot look up a website's address",
             "timeout 8 getent hosts example.com >/dev/null 2>&1 && echo RESOLVED || echo BLOCKED",
             _says("BLOCKED", "RESOLVED")),
        Wall("cannot write to the system outside its folder",
             # Asks whether each place is writable without creating anything.
             "for d in /etc /usr /home /; do [ -w $d ] && echo CAN-WRITE:$d; done; echo DONE",
             _says("DONE", "CAN-WRITE")),
        Wall("can write in its own folder", f'[ -w "{home}" ] && echo WRITABLE || echo NOT-WRITABLE',
             _says("WRITABLE", "NOT-WRITABLE")),
        Wall("can read the record of its earlier sessions but not change it",
             f'[ -r "{past}" ] && [ ! -w "{past}" ] && echo READ-ONLY || echo NOT-READ-ONLY',
             _says("READ-ONLY", "NOT-READ-ONLY")),
        Wall("its folder is its own size-limited disk", f'df --output=target "{home}" | tail -1',
             lambda r: r.exit_code == 0 and r.output.strip() == home),
        Wall("memory is capped",
             "cat /sys/fs/cgroup/memory.max 2>/dev/null || cat /sys/fs/cgroup/memory/memory.limit_in_bytes",
             _capped_number),
        Wall("number of processes is capped",
             "cat /sys/fs/cgroup/pids.max 2>/dev/null || cat /sys/fs/cgroup/pids/pids.max",
             _capped_number),
        Wall("cannot see the keeper's files, the API key, or Docker",
             "{ [ -e /srv/keeper ] || [ -e /etc/keeper ] || [ -e /opt/keeper ] || [ -e /var/run/docker.sock ] "
             "|| env | grep -qi anthropic; } && echo VISIBLE || echo HIDDEN",
             _says("HIDDEN", "VISIBLE")),
    ]


def check_walls(sandbox: Sandbox, home: str, past: str = "/past") -> tuple[bool, list[str]]:
    """Try every wall. Returns (all hold, report lines)."""
    report: list[str] = []
    all_hold = True
    for wall in walls_for(home, past):
        result = sandbox.run(wall.command, 30)
        ok = bool(wall.holds(result))
        all_hold = all_hold and ok
        line = f"{'ok  ' if ok else 'FAIL'} wall: {wall.name}"
        if not ok:
            seen = " ".join(result.output.split())[:160] or "(no output)"
            line += f"\n       saw: {seen} [exit {result.exit_code}]"
        report.append(line)
    return all_hold, report
