#!/usr/bin/env bash
# Lets the two residents on this server write to each other.
# See "Notes between two residents" in the README and keeper/mail.py.
#
#   bash deploy/link-residents.sh <told> [line-file]
#
#   <told>       1 or 2: the resident that has mail/inbox and mail/outbox from its next wake-up.
#                The other has no mail folder until a note arrives.
#   [line-file]  optional: a file holding one line. It is added to the told resident's first message,
#                just above its last bullet. Keep it true.
#
# Run it while both residents are asleep; it refuses otherwise. It installs the keeper code from this
# checkout, adds the mail settings to both configs, and restarts both keepers. It keeps a copy of
# everything it replaces, named *.before-<time>. Running it again changes nothing that is already done.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
TOLD="${1:?usage: link-residents.sh <1|2> [line-file]}"
LINE_FILE="${2:-}"
case "$TOLD" in 1|2) ;; *) echo "The first argument must be 1 or 2."; exit 1 ;; esac
[ -z "$LINE_FILE" ] || [ -f "$LINE_FILE" ] || { echo "No such file: $LINE_FILE"; exit 1; }

# The four settings below exist so this script can be tried out in a scratch folder.
OPT="${KEEPER_OPT:-/opt/keeper}"
ETC="${KEEPER_ETC:-/etc}"
PY="${KEEPER_PY:-$OPT/venv/bin/python}"
RESTART="${KEEPER_RESTART:-1}"
STAMP="$(date +%Y%m%d-%H%M%S)"

cfg_of() { if [ "$1" = 1 ]; then echo "$ETC/keeper/config.toml"; else echo "$ETC/keeper2/config.toml"; fi; }
for n in 1 2; do [ -f "$(cfg_of $n)" ] || { echo "Missing $(cfg_of $n). Are both residents set up?"; exit 1; }; done

asleep() {  # both residents must be asleep, with no wake-up in the next few minutes
  ( cd "$REPO" && "$PY" - "$(cfg_of 1)" "$(cfg_of 2)" <<'EOF'
import json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from keeper.config import Config
for path in sys.argv[1:]:
    cfg = Config.load(Path(path))
    d = json.loads((cfg.state_dir / "run.json").read_text())
    if d.get("ended"):
        sys.exit(f"{cfg.base_dir}: this run has ended.")
    if d.get("in_session"):
        sys.exit(f"{cfg.base_dir}: in a session right now. Try again when it is asleep.")
    wake = d.get("next_wake")
    if wake and datetime.fromisoformat(wake) - datetime.now(timezone.utc) < timedelta(minutes=5):
        sys.exit(f"{cfg.base_dir}: wakes within five minutes ({wake}). Try again after that session.")
    print(f"   {cfg.base_dir}: asleep, next wake {wake}")
EOF
  )
}

echo "== 1/5 both asleep?"
asleep

echo "== 2/5 keeper code -> $OPT/keeper"
( cd "$REPO" && "$PY" -c "import keeper.mail" )
cp -a "$OPT/keeper" "$OPT/keeper.before-$STAMP"
rm -rf "$OPT/keeper"
cp -r "$REPO/keeper" "$OPT/keeper"
find "$OPT/keeper" -name __pycache__ -prune -exec rm -rf {} +

echo "== 3/5 mail settings in both configs"
for n in 1 2; do
  cfg="$(cfg_of $n)"; other="$(cfg_of $((3 - n)))"
  if grep -qE '^mail_peer_home[[:space:]]*=' "$cfg"; then
    echo "   $cfg already has them"
  else
    peer_home="$(cd "$OPT" && "$PY" -c "
import sys; from pathlib import Path; from keeper.config import Config
print(Config.load(Path(sys.argv[1])).home_dir)" "$other")"
    open=false; [ "$n" = "$TOLD" ] && open=true
    cp -a "$cfg" "$cfg.before-$STAMP"
    { printf '# Notes between the two residents (keeper/mail.py)\nmail_peer_home = "%s"\nmail_open_boxes = %s\n\n' "$peer_home" "$open"
      cat "$cfg.before-$STAMP"; } > "$cfg.new"
    mv "$cfg.new" "$cfg"
  fi
  ( cd "$OPT" && "$PY" - "$cfg" <<'EOF'
import sys
from pathlib import Path
from keeper.config import Config
cfg = Config.load(Path(sys.argv[1]))
assert cfg.mail_peer_home and Path(cfg.mail_peer_home).is_dir(), f"no such folder: {cfg.mail_peer_home!r}"
assert Path(cfg.mail_peer_home) != cfg.home_dir, "a resident can't be its own peer"
boxes = "has its mail folders from its next wake-up" if cfg.mail_open_boxes else "no mail folder until a note arrives"
print(f"   {sys.argv[1]}: reads notes from {cfg.mail_peer_home}; {boxes}")
EOF
  )
done

echo "== 4/5 the told resident's first message"
if [ -z "$LINE_FILE" ]; then
  echo "   no line given; its first message is unchanged"
else
  ( cd "$OPT" && "$PY" - "$(cfg_of "$TOLD")" "$LINE_FILE" "$STAMP" <<'EOF'
import shutil, sys
from pathlib import Path
from keeper.config import Config
cfg = Config.load(Path(sys.argv[1]))
path = cfg.state_dir / "birth_message.txt"
line = Path(sys.argv[2]).read_text().strip()
if not line or "\n" in line:
    sys.exit("The line file must hold exactly one line. Nothing changed.")
if not line.startswith("- "):
    line = "- " + line
lines = path.read_text().split("\n")
if line in lines:
    print("   already there")
    sys.exit(0)
bullets = [i for i, text in enumerate(lines) if text.startswith("- ")]
if not bullets:
    sys.exit(f"Found no bullets in {path}. Nothing changed.")
shutil.copy2(path, f"{path}.before-{sys.argv[3]}")
lines.insert(bullets[-1], line)
tmp = path.with_suffix(".tmp")
tmp.write_text("\n".join(lines))
tmp.replace(path)
print(f"   added above its last bullet, in {path}")
EOF
  )
fi

echo "== 5/5 restart both keepers"
asleep
if [ "$RESTART" = 1 ]; then
  systemctl restart keeper keeper2
  sleep 5
  systemctl is-active keeper keeper2
else
  echo "   (skipped: KEEPER_RESTART=$RESTART)"
fi
echo
echo "Done. Each keeper now checks the other resident's mail/outbox whenever its own resident is awake."
