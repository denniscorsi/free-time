import json
import os
import subprocess

from conftest import BIRTH, TZ
from keeper.archive import Archive, snapshot_home
from keeper.config import Config
from keeper.logs import RunLog
from keeper.sandbox import LocalSandbox


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def test_snapshot_copies_only_plain_files(tmp_path):
    home = tmp_path / "home"
    box = LocalSandbox(home)
    (home / "notes").mkdir()
    (home / "notes" / "day1.md").write_text("hello")
    (home / "big.bin").write_bytes(b"x" * 3_000_000)
    (home / ".git").mkdir()
    (home / ".git" / "config").write_text("[core]")
    secret = tmp_path / "host-secret.txt"
    secret.write_text("HOST SECRET")
    os.symlink(secret, home / "link-to-host-file")
    os.symlink(tmp_path, home / "link-to-host-dir")
    os.mkfifo(home / "pipe")

    dest = tmp_path / "archive" / "home"
    left_out = snapshot_home(box, dest, max_file_bytes=1_000_000, max_total_bytes=50_000_000)

    assert (dest / "notes" / "day1.md").read_text() == "hello"
    assert not (dest / "big.bin").exists()
    assert not (dest / ".git").exists()
    assert not (dest / "link-to-host-file").exists() and not (dest / "link-to-host-dir").exists()
    assert not (dest / "pipe").exists()
    everything = "".join(p.read_text() for p in dest.rglob("*") if p.is_file())
    assert "HOST SECRET" not in everything
    listed = (dest / "_NOT_COPIED.md").read_text()
    for name in ("big.bin", "link-to-host-file", "link-to-host-dir", "pipe"):
        assert name in listed
    assert len(left_out) == 4


def test_snapshot_replaces_the_previous_one(tmp_path):
    home = tmp_path / "home"
    box = LocalSandbox(home)
    (home / "a.txt").write_text("a")
    dest = tmp_path / "archive" / "home"
    snapshot_home(box, dest, 10**6, 10**8)
    (home / "a.txt").unlink()
    (home / "b.txt").write_text("b")
    snapshot_home(box, dest, 10**6, 10**8)
    assert sorted(p.name for p in dest.iterdir()) == ["b.txt"]


def test_total_size_limit(tmp_path):
    home = tmp_path / "home"
    box = LocalSandbox(home)
    for i in range(5):
        (home / f"f{i}.bin").write_bytes(b"x" * 400_000)
    dest = tmp_path / "archive" / "home"
    left_out = snapshot_home(box, dest, 10**6, 1_000_000)
    assert len(list(dest.glob("f*.bin"))) == 2 and len(left_out) == 3


def test_publish_commits_and_pushes_and_reads_replies(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"))
    subprocess.run(["git", "clone", "-q", str(remote), str(cfg.archive_dir)], check=True, capture_output=True)
    git(cfg.archive_dir, "checkout", "-q", "-b", "main")

    box = LocalSandbox(cfg.home_dir)
    (cfg.home_dir / "poem.md").write_text("a small poem")
    (cfg.home_dir / ".gitignore").write_text("*.md\n")  # must not hide files from the archive
    log = RunLog(cfg.log_dir, TZ)
    log.timeline("Session 1: test")
    arch = Archive(cfg, box, log)

    assert arch.replies() is None
    arch.pull(BIRTH)  # an empty remote is not an error
    arch.publish(BIRTH, {"state": "running", "sessions": 1}, "session 1 (sleep)")  # first push sets the upstream

    # A person answers from their phone by committing replies.md to the repo.
    other = tmp_path / "phone"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True, capture_output=True)
    assert (other / "home" / "poem.md").read_text() == "a small poem"
    assert json.loads((other / "status.json").read_text())["sessions"] == 1
    assert (other / "logs" / "timeline.md").exists()
    (other / "from-human").mkdir(exist_ok=True)
    (other / "from-human" / "replies.md").write_text("Yes, you can have numpy.")
    git(other, "add", "-A")
    git(other, "-c", "user.name=d", "-c", "user.email=d@x", "commit", "-q", "-m", "reply")
    git(other, "push", "-q")

    arch.pull(BIRTH)
    assert arch.replies() == "Yes, you can have numpy."

    # Next session: more files, publish again, and it arrives on the remote.
    (cfg.home_dir / "second.md").write_text("more")
    arch.publish(BIRTH, {"state": "running", "sessions": 2}, "session 2 (sleep)")
    git(other, "pull", "-q")
    assert (other / "home" / "second.md").read_text() == "more"
    assert "session 2 (sleep)" in git(other, "log", "--oneline")
    assert not (cfg.log_dir / "keeper.log").exists(), (cfg.log_dir / "keeper.log").read_text()


def test_publish_without_git_still_writes_the_folder(tmp_path):
    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"))
    box = LocalSandbox(cfg.home_dir)
    (cfg.home_dir / "x.txt").write_text("x")
    log = RunLog(cfg.log_dir, TZ)
    Archive(cfg, box, log).publish(BIRTH, {"state": "running"}, "session 1")
    assert (cfg.archive_dir / "home" / "x.txt").exists()
    assert (cfg.archive_dir / "status.json").exists()
