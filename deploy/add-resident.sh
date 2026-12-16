#!/usr/bin/env bash
# Adds another resident to a server that already runs one (set up by deploy/setup.sh).
# Run as root from the project folder:   bash deploy/add-resident.sh 2
#
# Everything for resident N gets its own name, and nothing that belongs to the first resident is touched:
#   /srv/keeperN        its folder, logs, state, past and archive
#   /etc/keeperN        its config and API key file
#   residentN           its container (no network, same limits as the first)
#   keeperN             its command          (keeper2 status, keeper2 walls, ...)
#   keeperN.service     its service
# The keeper code in /opt/keeper and the container image are shared, so both residents run the same program.
# It is safe to run again: it never touches an existing run or a resident's folder.
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "Please run as root."; exit 1; }

N="${1:-}"
case "$N" in
  [2-9]) ;;
  *) echo "Usage: bash deploy/add-resident.sh N     (N is 2 to 9; the first resident has no number)"; exit 1 ;;
esac

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="/srv/keeper$N"
ETC="/etc/keeper$N"
NAME="resident$N"
CMD="keeper$N"
KEY="/root/.ssh/keeper_archive$N"
ALIAS="github-archive$N"
HOME_SIZE=4G
TZ_NAME=America/New_York          # keep the same as `timezone` in the config

[ -d /opt/keeper/keeper ] && [ -x /opt/keeper/venv/bin/python ] && [ -f /etc/keeper/config.toml ] \
  || { echo "The first resident isn't set up here. Run deploy/setup.sh first."; exit 1; }
docker image inspect keeper-resident >/dev/null 2>&1 \
  || { echo "The container image is missing. Run deploy/setup.sh first."; exit 1; }

echo "== 1/7 swap space (a safety net, since two containers share this server's memory)"
if [ -z "$(swapon --show --noheadings)" ]; then
  if [ ! -f /swapfile ]; then
    fallocate -l 2G /swapfile
    chmod 600 /swapfile
    mkswap -q /swapfile
  fi
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo "/swapfile none swap sw 0 0" >> /etc/fstab
else
  echo "   swap is already on; leaving it alone"
fi

echo "== 2/7 folders"
mkdir -p "$BASE/state" "$BASE/logs" "$BASE/past" "$ETC"
chmod 755 "$BASE/past"
chmod 700 "$BASE/state" "$ETC"

echo "== 3/7 its folder (a fixed-size disk of its own)"
if ! mountpoint -q "$BASE/home"; then
  if [ ! -f "$BASE/home.img" ]; then
    fallocate -l "$HOME_SIZE" "$BASE/home.img"
    mkfs.ext4 -q -F "$BASE/home.img"
  fi
  mkdir -p "$BASE/home"
  grep -q "^$BASE/home.img " /etc/fstab || echo "$BASE/home.img $BASE/home ext4 loop,nosuid,nodev 0 2" >> /etc/fstab
  mount "$BASE/home"
  rmdir "$BASE/home/lost+found" 2>/dev/null || true
  chown 1000:1000 "$BASE/home"
fi

echo "== 4/7 its machine (a container with no network)"
if docker inspect "$NAME" >/dev/null 2>&1; then
  echo "   container '$NAME' already exists; leaving it alone"
else
  docker run -d --name "$NAME" --hostname home --restart unless-stopped \
    --network none \
    --memory 1g --memory-swap 1g --cpus 1 --pids-limit 256 \
    --cap-drop ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp:rw,size=256m,mode=1777 \
    -e TZ="$TZ_NAME" \
    -v "$BASE/home:/home/resident" \
    -v "$BASE/past:/past:ro" \
    keeper-resident >/dev/null
fi

echo "== 5/7 config (a copy of the first resident's, pointed at its own folders) and API key file"
if [ ! -f "$ETC/config.toml" ]; then
  if grep -qE '^(base_dir|container)[[:space:]]*=' /etc/keeper/config.toml; then
    echo "The first resident's config already sets base_dir or container; edit $ETC/config.toml by hand."; exit 1
  fi
  { printf '# Resident %s. Same settings as the first resident; only these two lines differ.\n' "$N"
    printf 'base_dir = "%s"\ncontainer = "%s"\n\n' "$BASE" "$NAME"
    cat /etc/keeper/config.toml; } > "$ETC/config.toml"
fi
( cd /opt/keeper && ./venv/bin/python - "$ETC/config.toml" "$BASE" "$NAME" <<'PY'
import sys
from keeper.config import Config
cfg = Config.load(sys.argv[1])
assert cfg.base_dir == sys.argv[2] and cfg.container == sys.argv[3], (cfg.base_dir, cfg.container)
print(f"   config reads back: base_dir={cfg.base_dir} container={cfg.container}")
PY
)
if [ ! -f "$ETC/env" ]; then
  printf 'ANTHROPIC_API_KEY=\nPYTHONUNBUFFERED=1\n' > "$ETC/env"
  chmod 600 "$ETC/env"
fi

echo "== 6/7 the '$CMD' command and service (installed, not started)"
cat > "/usr/local/bin/$CMD" <<EOF
#!/bin/sh
# Runs a keeper command for resident $N, with its own config and API key.
set -a; . $ETC/env; set +a
cd /opt/keeper && exec ./venv/bin/python -m keeper --config $ETC/config.toml "\$@"
EOF
chmod 755 "/usr/local/bin/$CMD"
sed -e "s|^Description=.*|Description=Keeper $N: wakes resident $N, keeps its energy ledger, logs what it does|" \
    -e "s|/etc/keeper/|$ETC/|g" \
    "$REPO/deploy/keeper.service" > "/etc/systemd/system/$CMD.service"
grep -q "EnvironmentFile=$ETC/env" "/etc/systemd/system/$CMD.service" \
  && grep -q -- "--config $ETC/config.toml run" "/etc/systemd/system/$CMD.service" \
  || { echo "The service file didn't come out right; not continuing."; exit 1; }
systemctl daemon-reload

echo "== 7/7 a key of its own for its private archive repo"
mkdir -p /root/.ssh && chmod 700 /root/.ssh
[ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -C "keeper-archive$N" -f "$KEY"
if ! grep -q "^Host $ALIAS\$" /root/.ssh/config 2>/dev/null; then
  printf '\nHost %s\n  HostName github.com\n  HostKeyAlias github.com\n  User git\n  IdentityFile %s\n  IdentitiesOnly yes\n' \
    "$ALIAS" "$KEY" >> /root/.ssh/config
fi

cat <<EOF

Done. Three things left for a person:

1. Put an API key in $ETC/env   (the line  ANTHROPIC_API_KEY=sk-ant-...)

2. Add this as a deploy key on resident $N's private GitHub repo, with "Allow write access" ticked:

$(cat "$KEY.pub")

   then run (note the host name, which picks this key):
     bash deploy/connect-archive.sh git@$ALIAS:YOUR-NAME/YOUR-REPO.git $BASE/archive

3. Test, then start:
     $CMD walls
     $CMD rehearse
     $CMD init --birth "YYYY-MM-DD 09:00"
     systemctl enable --now $CMD
EOF
