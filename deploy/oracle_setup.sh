#!/usr/bin/env bash
# FIOS, always on: set up a fresh Ubuntu 24.04 server (made for Oracle Cloud Always Free; any Ubuntu 24.04
# VM works). Run it on the server as the normal user (ubuntu), not with sudo:
#     FIOS_GH_TOKEN=<read-only GitHub token> bash oracle_setup.sh
# Safe to run again. At the end it prints the address and password of your online FIOS.
set -euo pipefail

REPO="vaibhavduggal/fios1"
BRANCH="${FIOS_BRANCH:-claude/admiring-edison-h324vd}"
DIR="$HOME/FIOS"
say() { printf '\n[FIOS setup] %s\n' "$*"; }

say "Installing Python, git and Caddy (the web server that adds HTTPS)"
sudo apt-get update -y -q
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3 python3-venv git caddy iptables-persistent curl

if [ "$(free -m | awk '/^Swap:/ {print $2}')" = "0" ]; then
  say "Adding 2 GB of swap (protection against running out of memory)"
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

if [ ! -d "$DIR/.git" ]; then
  TOKEN="${FIOS_GH_TOKEN:-}"
  if [ -z "$TOKEN" ]; then read -rsp "GitHub token (read access to $REPO): " TOKEN; echo; fi
  say "Downloading FIOS ($BRANCH)"
  git clone -q --branch "$BRANCH" "https://x-access-token:${TOKEN}@github.com/${REPO}.git" "$DIR"
  git -C "$DIR" remote set-url origin "https://github.com/${REPO}.git"   # the token is not kept
fi
cd "$DIR"

say "Preparing FIOS's Python environment"
python3 run_fios.py --setup

if ! grep -qE '^FIOS_PASSWORD=.+' fios.env; then
  python3 run_fios.py --set FIOS_PASSWORD "$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
fi
if ! grep -qE '^TYPESAFE_API_KEY=.+' fios.env; then
  read -rsp "Jev (TypeSafe) key: " JEV; echo
  python3 run_fios.py --set TYPESAFE_API_KEY "$JEV"
fi
if [ -n "${FIOS_BLOB_TOKEN:-}" ]; then  # optional: bring the Vercel history along
  python3 run_fios.py --set BLOB_READ_WRITE_TOKEN "$FIOS_BLOB_TOKEN"
fi
chmod 600 fios.env

say "Installing FIOS as a service (runs all the time, restarts itself)"
sudo python3 run_fios.py --install

say "Opening ports 80 and 443 in the server's own firewall"
for p in 80 443; do
  sudo iptables -C INPUT -p tcp -m state --state NEW --dport "$p" -j ACCEPT 2>/dev/null \
    || sudo iptables -I INPUT 1 -p tcp -m state --state NEW --dport "$p" -j ACCEPT
done
sudo netfilter-persistent save >/dev/null

IP="$(curl -fsS https://api.ipify.org)"
HOST="$(echo "$IP" | tr . -).sslip.io"
say "HTTPS address: https://$HOST"
printf '%s {\n\treverse_proxy 127.0.0.1:8000\n}\n' "$HOST" | sudo tee /etc/caddy/Caddyfile >/dev/null
sudo systemctl enable -q caddy
sudo systemctl restart caddy

for _ in $(seq 1 90); do curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 && break; sleep 2; done
PW="$(grep -E '^FIOS_PASSWORD=' fios.env | cut -d= -f2-)"
cat <<MSG

==================================================================
 FIOS is running on this server, all the time.

 Address:   https://$HOST
 Password:  $PW     (any user name)

 On your computer, put these two lines in the FIOS folder's fios.env:
   FIOS_SERVER=https://$HOST
   FIOS_SERVER_PASSWORD=$PW
 then run:  python run_fios.py

 If the address does not open: in Oracle Cloud, add ingress rules for
 TCP ports 80 and 443 from 0.0.0.0/0 to the instance's subnet security list.
 Status: systemctl status fios     Logs: ~/FIOS/logs/
 Update FIOS later: bash ~/FIOS/deploy/update.sh
==================================================================
MSG
