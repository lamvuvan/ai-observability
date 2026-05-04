#!/usr/bin/env bash
# Cài alerter service (Story 3) trên 1 node Linux có Python 3.10+.
# Idempotent.
#
# Bắt buộc env:
#   ALERTER_SLACK_WEBHOOK_URL
#   ALERTER_JIRA_BASE_URL
#   ALERTER_JIRA_EMAIL
#   ALERTER_JIRA_API_TOKEN
#   ALERTER_WEBHOOK_TOKEN          (random token để Kibana auth)
#   ALERTER_ES_PASSWORD            (password user `alerter_writer`)
# Tùy chọn:
#   ALERTER_KIBANA_BASE_URL        (link tới Kibana cho RCA doc trong message)
#   ALERTER_JIRA_PROJECT_KEY=DATA
#   ALERTER_JIRA_ISSUE_TYPE=Bug
#   ALERTER_JIRA_DEFAULT_ASSIGNEE_ACCOUNT_ID
#   RCA_REDIS_URL=redis://...      (chia sẻ với RCA worker)

set -euo pipefail

: "${ALERTER_SLACK_WEBHOOK_URL:?required}"
: "${ALERTER_JIRA_BASE_URL:?required}"
: "${ALERTER_JIRA_EMAIL:?required}"
: "${ALERTER_JIRA_API_TOKEN:?required}"
: "${ALERTER_WEBHOOK_TOKEN:?required}"
: "${ALERTER_ES_PASSWORD:?required (mapped to ES_PASSWORD)}"

: "${RCA_REDIS_URL:=redis://redis-1.kv-dwh-prod:6379/0}"
: "${ALERTER_ES_HOSTS:=https://es-node-1:9200,https://es-node-2:9200,https://es-node-3:9200}"
: "${ALERTER_ES_USERNAME:=alerter_writer}"
: "${ALERTER_JIRA_PROJECT_KEY:=DATA}"
: "${ALERTER_JIRA_ISSUE_TYPE:=Bug}"
: "${ALERTER_KIBANA_BASE_URL:=}"
: "${RCA_CLUSTER_LABEL:=kv-dwh-prod}"
: "${RCA_ENV_LABEL:=prod}"

INSTALL_DIR="/opt/ai-observability"
USER_NAME="alerter"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

log() { printf '\033[1;34m[install-alerter]\033[0m %s\n' "$*"; }

if ! id "$USER_NAME" &>/dev/null; then
  log "Creating system user $USER_NAME"
  useradd --system --no-create-home --shell /usr/sbin/nologin "$USER_NAME"
fi
install -d -o "$USER_NAME" -g "$USER_NAME" -m 0755 "$INSTALL_DIR"

log "Syncing repo to $INSTALL_DIR"
rsync -a --delete --exclude='.venv' --exclude='.git' --exclude='__pycache__' \
      "$REPO_ROOT/" "$INSTALL_DIR/"
chown -R "$USER_NAME:$USER_NAME" "$INSTALL_DIR"

if [[ ! -d "$INSTALL_DIR/.venv" ]]; then
  log "Creating virtualenv"
  sudo -u "$USER_NAME" python3 -m venv "$INSTALL_DIR/.venv"
fi
log "Installing package + gunicorn"
sudo -u "$USER_NAME" "$INSTALL_DIR/.venv/bin/pip" install --upgrade pip
sudo -u "$USER_NAME" "$INSTALL_DIR/.venv/bin/pip" install -e "$INSTALL_DIR"
sudo -u "$USER_NAME" "$INSTALL_DIR/.venv/bin/pip" install gunicorn

es_hosts_json=$(printf '%s' "$ALERTER_ES_HOSTS" | python3 -c '
import json, sys
hosts = [h.strip() for h in sys.stdin.read().split(",") if h.strip()]
print(json.dumps(hosts))
')

log "Writing /etc/default/alerter"
cat >/etc/default/alerter <<EOF
# Managed by deploy/install-alerter.sh — chứa secret, mode 0600.
ES_PASSWORD=${ALERTER_ES_PASSWORD}
ALERTER_ES_HOSTS=${es_hosts_json}
ALERTER_ES_USERNAME=${ALERTER_ES_USERNAME}

ALERTER_SLACK_WEBHOOK_URL=${ALERTER_SLACK_WEBHOOK_URL}
ALERTER_WEBHOOK_TOKEN=${ALERTER_WEBHOOK_TOKEN}

ALERTER_JIRA_BASE_URL=${ALERTER_JIRA_BASE_URL}
ALERTER_JIRA_EMAIL=${ALERTER_JIRA_EMAIL}
ALERTER_JIRA_API_TOKEN=${ALERTER_JIRA_API_TOKEN}
ALERTER_JIRA_PROJECT_KEY=${ALERTER_JIRA_PROJECT_KEY}
ALERTER_JIRA_ISSUE_TYPE=${ALERTER_JIRA_ISSUE_TYPE}
${ALERTER_JIRA_DEFAULT_ASSIGNEE_ACCOUNT_ID:+ALERTER_JIRA_DEFAULT_ASSIGNEE_ACCOUNT_ID=${ALERTER_JIRA_DEFAULT_ASSIGNEE_ACCOUNT_ID}}

RCA_REDIS_URL=${RCA_REDIS_URL}
RCA_CLUSTER_LABEL=${RCA_CLUSTER_LABEL}
RCA_ENV_LABEL=${RCA_ENV_LABEL}

ALERTER_KIBANA_BASE_URL=${ALERTER_KIBANA_BASE_URL}
ALERTER_REDIS_CONSUMER_NAME=alerter-$(hostname -s)
LOG_LEVEL=INFO
EOF
chmod 0600 /etc/default/alerter
chown "$USER_NAME:$USER_NAME" /etc/default/alerter

log "Installing systemd unit"
install -m 0644 "$REPO_ROOT/deploy/alerter.service" /etc/systemd/system/alerter.service
systemctl daemon-reload
systemctl enable alerter.service
systemctl restart alerter.service

sleep 3
systemctl --no-pager --lines=20 status alerter.service || true

log "Done."
log "Health check: curl http://$(hostname -s):8088/healthz"
log "Tail logs:    journalctl -u alerter -f"
