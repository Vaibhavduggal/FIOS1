#!/usr/bin/env bash
# Update the online FIOS to the latest code and restart it. Run on the server: bash ~/FIOS/deploy/update.sh
set -euo pipefail
cd "$HOME/FIOS"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
read -rsp "GitHub token (read access): " TOKEN; echo
git pull -q "https://x-access-token:${TOKEN}@github.com/vaibhavduggal/fios1.git" "$BRANCH"
python3 run_fios.py --setup
sudo systemctl restart fios
echo "[FIOS] updated to $(git log -1 --format='%h %s') and restarted"
