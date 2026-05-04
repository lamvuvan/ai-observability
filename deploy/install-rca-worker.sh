#!/usr/bin/env bash
# Cài RCA worker (Story 2) như systemd service trên 1 node có Python 3.10+.
# Idempotent.
#
# Usage:
#   OPENAI_API_KEY=sk-... \
#   RCA_ES_PASSWORD=xxx \
#   RCA_REDIS_URL=redis://redis-1.kv-dwh-prod:6379/0 \
#   sudo -E ./deploy/install-rca-worker.sh

set -euo pipefail

: "${OPENAI_API_KEY:?OPENAI_API_KEY required}"
: "${RCA_ES_PASSWORD:?RCA_ES_PASSWORD required (mapped to ES_PASSWORD env)}"
: "${RCA_REDIS_URL:=redis://redis-1.kv-dwh-prod:6379/0}"
: "${RCA_ES_HOSTS:=https://es-node-1:9200,https://es-node-2:9200,https://es-node-3:9200}"
: "${RCA_ES_USERNAME:=rca_agent}"
: "${RCA_OPENAI_MODEL:=gpt-4o-2024-08-06}"
: "${RCA_CLUSTER_LABEL:=kv-dwh-prod}"
: "${RCA_ENV_LABEL:=prod}"

INSTALL_DIR="/opt/ai-observability"
USER_NAME="rca"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

log() { printf '\033[1;34m[install-rca]\033[0m %s\n' "$*"; }

# 1. User + dirs
if ! id "$USER_NAME" &>/dev/null; then
  log "Creating system user $USER_NAME"
  useradd --system --no-create-home --shell /usr/sbin/nologin "$USER_NAME"
fi
install -d -o "$USER_NAME" -g "$USER_NAME" -m 0755 "$INSTALL_DIR" /var/log/rca-worker

# 2. Sync code
log "Syncing repo to $INSTALL_DIR"
rsync -a --delete --exclude='.venv' --exclude='.git' --exclude='__pycache__' \
      "$REPO_ROOT/" "$INSTALL_DIR/"
chown -R "$USER_NAME:$USER_NAME" "$INSTALL_DIR"

# 3. Virtualenv + deps
if [[ ! -d "$INSTALL_DIR/.venv" ]]; then
  log "Creating virtualenv"
  sudo -u "$USER_NAME" python3 -m venv "$INSTALL_DIR/.venv"
fi
log "Installing/upgrading package + deps"
sudo -u "$USER_NAME" "$INSTALL_DIR/.venv/bin/pip" install --upgrade pip
sudo -u "$USER_NAME" "$INSTALL_DIR/.venv/bin/pip" install -e "$INSTALL_DIR"

# 4. Env file (mode 0600 vì chứa OPENAI_API_KEY)
log "Writing /etc/default/rca-worker"
es_hosts_json=$(printf '%s' "$RCA_ES_HOSTS" | python3 -c '
import json, sys
hosts = [h.strip() for h in sys.stdin.read().split(",") if h.strip()]
print(json.dumps(hosts))
')

cat >/etc/default/rca-worker <<EOF
# Managed by deploy/install-rca-worker.sh
OPENAI_API_KEY=${OPENAI_API_KEY}
ES_PASSWORD=${RCA_ES_PASSWORD}
RCA_OPENAI_MODEL=${RCA_OPENAI_MODEL}
RCA_REDIS_URL=${RCA_REDIS_URL}
RCA_ES_HOSTS=${es_hosts_json}
RCA_ES_USERNAME=${RCA_ES_USERNAME}
RCA_CLUSTER_LABEL=${RCA_CLUSTER_LABEL}
RCA_ENV_LABEL=${RCA_ENV_LABEL}
RCA_REDIS_CONSUMER_NAME=rca-worker-$(hostname -s)
LOG_LEVEL=INFO
EOF
chmod 0600 /etc/default/rca-worker
chown "$USER_NAME:$USER_NAME" /etc/default/rca-worker

# 5. systemd unit
log "Installing systemd unit"
install -m 0644 "$REPO_ROOT/deploy/rca-worker.service" /etc/systemd/system/rca-worker.service
systemctl daemon-reload
systemctl enable rca-worker.service
systemctl restart rca-worker.service

sleep 2
systemctl --no-pager --lines=20 status rca-worker.service || true

log "Done. Follow logs: journalctl -u rca-worker -f"
