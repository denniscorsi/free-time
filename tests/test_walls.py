"""The wall check itself, against a stand-in container.

The real container can't be started in the test environment, so these tests prove the
checker's judgement: it passes a properly sealed container and names each wall that is down.
`keeper walls` on the server is the real test.
"""

from keeper.sandbox import ExecResult, Sandbox
from keeper.walls import check_walls, walls_for

HOME = "/home/resident"

SEALED = {
    "id -u": ("1000\n", 0),
    "CapEff": ("CapEff:\t0000000000000000\n", 0),
    "/sys/class/net": ("lo\n", 0),
    "/dev/tcp/1.1.1.1/443": ("BLOCKED\n", 0),
    "getent hosts": ("BLOCKED\n", 0),
    "for d in /etc": ("DONE\n", 0),
    '[ -r "/past"': ("READ-ONLY\n", 0),
    "[ -w": ("WRITABLE\n", 0),
    "df --output=target": ("/home/resident\n", 0),
    "memory.max": ("1073741824\n", 0),
    "pids.max": ("256\n", 0),
    "docker.sock": ("HIDDEN\n", 0),
}


class StandIn(Sandbox):
    def __init__(self, answers):
        self.home = HOME
        self.answers = answers
        self.commands = []

    def run(self, command, timeout):
        self.commands.append(command)
        for key, (output, code) in self.answers.items():
            if key in command:
                return ExecResult(output, code)
        return ExecResult("", 127)


def test_a_sealed_container_passes_every_wall():
    box = StandIn(SEALED)
    holds, report = check_walls(box, HOME)
    assert holds, report
    assert len(report) == len(walls_for(HOME)) == 12 and all(line.startswith("ok") for line in report)
    assert len(box.commands) == 12


def broken(key, output, code=0):
    return StandIn({**SEALED, key: (output, code)})


def test_each_wall_that_is_down_is_caught_and_named():
    cases = [
        ("id -u", "0\n", "ordinary user"),
        ("CapEff", "CapEff:\t00000000a80425fb\n", "special privileges"),
        ("/sys/class/net", "eth0\nlo\n", "network interface"),
        ("/dev/tcp/1.1.1.1/443", "CONNECTED\n", "connection to the internet"),
        ("getent hosts", "RESOLVED\n", "website's address"),
        ("for d in /etc", "CAN-WRITE:/etc\nDONE\n", "outside its folder"),
        ('[ -r "/past"', "NOT-READ-ONLY\n", "record of its earlier sessions"),
        ("[ -w", "NOT-WRITABLE\n", "own folder"),
        ("df --output=target", "/\n", "size-limited disk"),
        ("memory.max", "max\n", "memory is capped"),
        ("pids.max", "max\n", "processes is capped"),
        ("docker.sock", "VISIBLE\n", "keeper's files"),
    ]
    for key, output, phrase in cases:
        holds, report = check_walls(broken(key, output), HOME)
        failed = [line for line in report if line.startswith("FAIL")]
        assert not holds and len(failed) == 1 and phrase in failed[0], (key, report)
        assert "saw:" in failed[0]


def test_a_check_that_cannot_run_counts_as_a_failure():
    holds, report = check_walls(StandIn({}), HOME)  # every command "not found"
    assert not holds and all(line.startswith("FAIL") for line in report)
    # an unlimited cgroup v1 value is not a cap either
    holds, _ = check_walls(broken("memory.max", "9223372036854771712\n"), HOME)
    assert not holds


def test_the_wall_commands_run_in_a_real_shell(tmp_path):
    """On this (unsealed) test machine the walls must be reported down, not crash or pass by accident."""
    from keeper.sandbox import LocalSandbox

    holds, report = check_walls(LocalSandbox(tmp_path / "home"), str(tmp_path / "home"))
    assert not holds
    assert any(line.startswith("ok") and "own folder" in line for line in report)
