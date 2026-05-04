#!/usr/bin/env bash
# Cài Filebeat trên 1 node Airflow / Spark / HDFS (Linux, systemd).
# Idempotent: chạy lại nhiều lần OK.
#
# Usage:
#   NODE_ROLE=airflow|spark|hdfs \
#   ES_HOSTS='["https://es-node-1:9200"]' \
#   ES_USERNAME=filebeat_ingest \
#   ES_PASSWORD=xxx \
#   LABELS_ENV=prod LABELS_CLUSTER=kv-dwh-prod \
#   sudo -E ./deploy/install-filebeat.sh

set -euo pipefail

: "${NODE_ROLE:?NODE_ROLE must be one of: airflow, spark, hdfs}"
: "${ES_HOSTS:?ES_HOSTS required, e.g. '[\"https://es-node-1:9200\"]'}"
: "${ES_PASSWORD:?ES_PASSWORD required}"
ES_USERNAME="${ES_USERNAME:-filebeat_ingest}"
LABELS_ENV="${LABELS_ENV:-prod}"
LABELS_CLUSTER="${LABELS_CLUSTER:-kv-dwh-prod}"
FILEBEAT_VERSION="${FILEBEAT_VERSION:-8.13.4}"

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONF_DIR="/etc/filebeat"

log() { printf '\033[1;34m[install-filebeat]\033[0m %s\n' "$*"; }

case "$NODE_ROLE" in
  airflow|spark|hdfs) ;;
  *) echo "Invalid NODE_ROLE: $NODE_ROLE" >&2; exit 1 ;;
esac

# --- 1. Install package if missing ------------------------------------------
if ! command -v filebeat >/dev/null 2>&1; then
  log "Installing filebeat ${FILEBEAT_VERSION}"
  if command -v apt-get >/dev/null 2>&1; then
    curl -fsSL https://artifacts.elastic.co/GPG-KEY-elasticsearch \
      | gpg --dearmor -o /usr/share/keyrings/elastic.gpg
    echo "deb [signed-by=/usr/share/keyrings/elastic.gpg] https://artifacts.elastic.co/packages/8.x/apt stable main" \
      > /etc/apt/sources.list.d/elastic-8.x.list
    apt-get update
    apt-get install -y "filebeat=${FILEBEAT_VERSION}"
  elif command -v yum >/dev/null 2>&1; then
    rpm --import https://artifacts.elastic.co/GPG-KEY-elasticsearch
    cat >/etc/yum.repos.d/elastic.repo <<EOF
[elastic-8.x]
name=Elastic repository for 8.x packages
baseurl=https://artifacts.elastic.co/packages/8.x/yum
gpgcheck=1
gpgkey=https://artifacts.elastic.co/GPG-KEY-elasticsearch
enabled=1
autorefresh=1
type=rpm-md
EOF
    yum install -y "filebeat-${FILEBEAT_VERSION}"
  else
    echo "Unsupported distro: need apt-get or yum" >&2; exit 1
  fi
else
  log "Filebeat already installed ($(filebeat version 2>/dev/null | head -1))"
fi

# --- 2. Deploy configs -------------------------------------------------------
log "Deploying common.yml → ${CONF_DIR}/filebeat.yml"
install -m 0640 -o root -g root "${REPO_ROOT}/filebeat/common.yml" "${CONF_DIR}/filebeat.yml"

log "Deploying inputs for role=${NODE_ROLE}"
install -d -m 0755 "${CONF_DIR}/inputs.d"
# Clean stale inputs from previous roles
rm -f "${CONF_DIR}/inputs.d/"*.yml
install -m 0640 "${REPO_ROOT}/filebeat/inputs.d/${NODE_ROLE}.yml" "${CONF_DIR}/inputs.d/${NODE_ROLE}.yml"

# --- 3. Write secret + env -------------------------------------------------
log "Writing /etc/default/filebeat (env vars for systemd)"
cat >/etc/default/filebeat <<EOF
# Managed by deploy/install-filebeat.sh — edit via rerun with new env vars.
ES_HOSTS='${ES_HOSTS}'
ES_USERNAME='${ES_USERNAME}'
ES_PASSWORD='${ES_PASSWORD}'
LABELS_ENV='${LABELS_ENV}'
LABELS_CLUSTER='${LABELS_CLUSTER}'
EOF
chmod 0600 /etc/default/filebeat

# --- 4. systemd drop-in so EnvironmentFile is loaded -------------------------
install -d /etc/systemd/system/filebeat.service.d
cat >/etc/systemd/system/filebeat.service.d/override.conf <<'EOF'
[Service]
EnvironmentFile=-/etc/default/filebeat
EOF
systemctl daemon-reload

# --- 5. Validate config -----------------------------------------------------
log "Running filebeat test config"
filebeat test config -c "${CONF_DIR}/filebeat.yml"

log "Running filebeat test output"
filebeat test output -c "${CONF_DIR}/filebeat.yml"

# --- 6. Enable & restart ----------------------------------------------------
systemctl enable filebeat
systemctl restart filebeat
systemctl --no-pager --lines=20 status filebeat || true

log "Done. Follow logs: journalctl -u filebeat -f"
