#!/usr/bin/env bash
# Sets up a fresh Ubuntu 24.04 server to run the keeper.
# Run once, as root, from the project folder:   bash deploy/setup.sh
# It is safe to run again: it never touches an existing run or the resident's folder.
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "Please run as root."; exit 1; }

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE=/srv/keeper
HOME_SIZE=4G                      # the resident's whole disk
TZ_NAME=America/New_York          # keep the same as `timezone` in config.toml

echo "== 1/8 packages"
apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q docker.io git python3-venv tzdata
systemctl enable --now docker >/dev/null

echo "== 2/8 keeper code -> /opt/keeper"
mkdir -p /opt/keeper
rm -rf /opt/keeper/keeper
cp -r "$REPO/keeper" /opt/keeper/keeper
[ -d /opt/keeper/venv ] || python3 -m venv /opt/keeper/venv
/opt/keeper/venv/bin/pip install -q -U pip anthropic

echo "== 3/8 folders"
mkdir -p "$BASE/state" "$BASE/logs" "$BASE/past" /etc/keeper
chmod 755 "$BASE/past"
chmod 700 "$BASE/state" /etc/keeper

echo "== 4/8 the resident's folder (a fixed-size disk, so it can never fill the server)"
if ! mountpoint -q "$BASE/home"; then
  if [ ! -f "$BASE/home.img" ]; then
    fallocate -l "$HOME_SIZE" "$BASE/home.img"
    mkfs.ext4 -q -F "$BASE/home.img"
  fi
  mkdir -p "$BASE/home"
  grep -q "$BASE/home.img" /etc/fstab || echo "$BASE/home.img $BASE/home ext4 loop,nosuid,nodev 0 2" >> /etc/fstab
  mount "$BASE/home"
  rmdir "$BASE/home/lost+found" 2>/dev/null || true
  chown 1000:1000 "$BASE/home"
fi

echo "== 5/8 the resident's machine (a container with no network)"
docker build -q -t keeper-resident "$REPO/sandbox" >/dev/null
if docker inspect resident >/dev/null 2>&1; then
  echo "   container 'resident' already exists; leaving it alone"
else
  docker run -d --name resident --hostname home --restart unless-stopped \
    --network none \
    --memory 1g --memory-swap 1g --cpus 1 --pids-limit 256 \
    --cap-drop ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp:rw,size=256m,mode=1777 \
    -e TZ="$TZ_NAME" \
    -v "$BASE/home:/home/resident" \
    -v "$BASE/past:/past:ro" \
    keeper-resident >/dev/null
fi

echo "== 6/8 config and API key file"
[ -f /etc/keeper/config.toml ] || cp "$REPO/config.toml" /etc/keeper/config.toml
if [ ! -f /etc/keeper/env ]; then
  printf 'ANTHROPIC_API_KEY=\nPYTHONUNBUFFERED=1\n' > /etc/keeper/env
  chmod 600 /etc/keeper/env
fi

echo "== 7/8 the 'keeper' command and the service (installed, not started)"
cat > /usr/local/bin/keeper <<'EOF'
#!/bin/sh
# Runs a keeper command with the server's config and API key.
set -a; . /etc/keeper/env; set +a
cd /opt/keeper && exec ./venv/bin/python -m keeper --config /etc/keeper/config.toml "$@"
EOF
chmod 755 /usr/local/bin/keeper
cp "$REPO/deploy/keeper.service" /etc/systemd/system/keeper.service
systemctl daemon-reload

echo "== 8/8 a key the server will use to push to the private archive repo"
mkdir -p /root/.ssh && chmod 700 /root/.ssh
[ -f /root/.ssh/keeper_archive ] || ssh-keygen -q -t ed25519 -N "" -C keeper-archive -f /root/.ssh/keeper_archive
if ! grep -q keeper_archive /root/.ssh/config 2>/dev/null; then
  printf 'Host github.com\n  IdentityFile /root/.ssh/keeper_archive\n  IdentitiesOnly yes\n' >> /root/.ssh/config
fi
ssh-keyscan -t ed25519 github.com >> /root/.ssh/known_hosts 2>/dev/null || true

cat <<EOF

Done. Three things left for a person:

1. Put the API key in /etc/keeper/env   (the line  ANTHROPIC_API_KEY=sk-ant-...)

2. Add this as a deploy key on the private GitHub repo, with "Allow write access" ticked
   (repo -> Settings -> Deploy keys -> Add deploy key):

$(cat /root/.ssh/keeper_archive.pub)

   then run:   bash deploy/connect-archive.sh git@github.com:YOUR-NAME/YOUR-REPO.git

3. Test, then start:
     keeper walls                             # free; must end with ALL WALLS HOLD
     keeper rehearse                          # about \$1; should end with REHEARSAL PASSED
     keeper init --birth "YYYY-MM-DD 08:00"   # picks the end time, prints it and the birth message
     systemctl enable --now keeper            # it wakes for the first time at the birth time
EOF
