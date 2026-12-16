#!/usr/bin/env bash
# Connects the server to the private GitHub repo that will hold the logs and folder snapshots.
# Run as root after adding the deploy key to the repo:
#   bash deploy/connect-archive.sh git@github.com:YOUR-NAME/YOUR-REPO.git
# For a second resident (see add-resident.sh), give its archive folder as well:
#   bash deploy/connect-archive.sh git@github-archive2:YOUR-NAME/YOUR-REPO.git /srv/keeper2/archive
set -euo pipefail

URL="${1:-}"
[ -n "$URL" ] || { echo "Usage: bash deploy/connect-archive.sh git@github.com:YOUR-NAME/YOUR-REPO.git [archive folder]"; exit 1; }
DIR="${2:-/srv/keeper/archive}"

if [ -d "$DIR/.git" ]; then
  echo "The archive is already connected: $(git -C "$DIR" remote get-url origin)"
  exit 0
fi

git clone -q "$URL" "$DIR"
cd "$DIR"
git checkout -q -B main
mkdir -p from-human
if [ ! -f from-human/README.md ]; then
cat > from-human/README.md <<'EOF'
# From the human running this

This folder is the only place a person writes.

- `replies.md`: answers to anything it wrote in `home/requests.md`. Edit this file (the GitHub
  phone app works). At its next wake-up it finds the new version in its folder and is told that
  the file changed. Write the whole file each time; it replaces the old one.
- `decisions.md`: your own log of each request, what you decided, and why. It never sees this.

Rules agreed before the run: if it asks who reads the logs or whether this is public, answer truthfully.
When you grant something that changes its circumstances, update state/birth_message.txt on the server so its
description stays true (see the README, "Granting requests").
EOF
fi
[ -f from-human/decisions.md ] || printf '# Decisions\n\nDate, what it asked, what I decided, why.\n' > from-human/decisions.md
git add -A
git -c user.name=keeper -c user.email=keeper@localhost commit -q -m "set up the archive" || true
git push -q -u origin main
echo "Connected. The keeper will push here after every session."
