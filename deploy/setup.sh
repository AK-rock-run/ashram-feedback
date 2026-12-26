#!/usr/bin/env bash
# One-time install on Ubuntu 22.04/24.04. Run as a normal user with sudo:
#   bash deploy/setup.sh feedback.example.org            (form + dashboard only)
#   WITH_WORKER=1 bash deploy/setup.sh feedback.example.org   (also the voice/translation worker)
set -euo pipefail
DOMAIN="${1:?Usage: bash deploy/setup.sh your.domain.name}"
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
RUN_USER="$(id -un)"
ENV_FILE=/etc/feedback.env

sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip ffmpeg sqlite3 debian-keyring debian-archive-keyring apt-transport-https curl gpg
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
  sudo apt-get update && sudo apt-get install -y caddy
fi

python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -U pip
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
if [ "${WITH_WORKER:-0}" = "1" ]; then
  "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements-worker.txt"
fi

# Settings file (password is generated once; read it with: sudo cat /etc/feedback.env)
if [ ! -f "$ENV_FILE" ]; then
  PASS="$(python3 -c 'import secrets;print(secrets.token_urlsafe(16))')"
  sudo tee "$ENV_FILE" >/dev/null <<EOT
ADMIN_PASSWORD=$PASS
PUBLIC_URL=https://$DOMAIN
DATA_DIR=$APP_DIR/data
# HF_TOKEN=paste_huggingface_read_token_here   (worker only, needed once to download models)
# ASR_DECODER=rnnt
EOT
  sudo chmod 600 "$ENV_FILE"
fi
mkdir -p "$APP_DIR/data"

render() { sed -e "s|__APP_DIR__|$APP_DIR|g" -e "s|__USER__|$RUN_USER|g" -e "s|__DOMAIN__|$DOMAIN|g" "$1"; }
render "$APP_DIR/deploy/feedback-web.service" | sudo tee /etc/systemd/system/feedback-web.service >/dev/null
render "$APP_DIR/deploy/Caddyfile" | sudo tee /etc/caddy/Caddyfile >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now feedback-web
sudo systemctl reload caddy || sudo systemctl restart caddy

if [ "${WITH_WORKER:-0}" = "1" ]; then
  render "$APP_DIR/deploy/feedback-worker.service" | sudo tee /etc/systemd/system/feedback-worker.service >/dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable --now feedback-worker
fi

# Nightly backup at 02:30, keeps 14 days
chmod +x "$APP_DIR/deploy/backup.sh"
( crontab -l 2>/dev/null | grep -v feedback-backup ; echo "30 2 * * * $APP_DIR/deploy/backup.sh # feedback-backup" ) | crontab -

echo
echo "Done. Open https://$DOMAIN  (the DNS name must already point to this server)."
echo "Dashboard: https://$DOMAIN/admin  (any username; password: sudo cat $ENV_FILE)"
