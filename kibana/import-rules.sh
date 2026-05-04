#!/usr/bin/env bash
# Import alerting rules + webhook connector vào Kibana qua REST API.
# Idempotent: nếu đã tồn tại (cùng name) thì update.
#
# Usage:
#   KIBANA_URL=https://kibana.kv-dwh-prod \
#   KIBANA_USER=elastic KIBANA_PASS=xxx \
#   ALERTER_WEBHOOK_URL=http://alerter.internal:8088/webhook/proactive \
#   ALERTER_WEBHOOK_TOKEN=$(cat /etc/alerter/webhook.token) \
#   ./kibana/import-rules.sh

set -euo pipefail

: "${KIBANA_URL:?KIBANA_URL required}"
: "${KIBANA_USER:?KIBANA_USER required}"
: "${KIBANA_PASS:?KIBANA_PASS required}"
: "${ALERTER_WEBHOOK_URL:?ALERTER_WEBHOOK_URL required}"
: "${ALERTER_WEBHOOK_TOKEN:?ALERTER_WEBHOOK_TOKEN required}"

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KBN=(-sS -u "${KIBANA_USER}:${KIBANA_PASS}" -H "kbn-xsrf: true" -H "Content-Type: application/json")

log() { printf '\033[1;34m[kibana-import]\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31m[kibana-import:error]\033[0m %s\n' "$*" >&2; exit 1; }

# --- 1. Connector ----------------------------------------------------------
log "Looking up existing connector by name…"
CONN_NAME="ai-observability alerter webhook"
CONN_ID=$(curl "${KBN[@]}" "${KIBANA_URL}/api/actions/connectors" \
  | python3 -c "
import sys, json
data = json.load(sys.stdin)
for c in data:
    if c.get('name') == sys.argv[1]:
        print(c['id']); break
" "$CONN_NAME" || true)

CONN_BODY=$(python3 -c "
import json, os
tpl = json.load(open(os.environ['REPO_ROOT']+'/kibana/connectors/alerter-webhook.json'))
tpl['config']['url'] = os.environ['ALERTER_WEBHOOK_URL']
tpl['config']['headers']['Authorization'] = 'Bearer ' + os.environ['ALERTER_WEBHOOK_TOKEN']
print(json.dumps(tpl))
" REPO_ROOT="$REPO_ROOT" ALERTER_WEBHOOK_URL="$ALERTER_WEBHOOK_URL" \
   ALERTER_WEBHOOK_TOKEN="$ALERTER_WEBHOOK_TOKEN")

if [[ -z "$CONN_ID" ]]; then
  log "Creating connector"
  CONN_ID=$(curl "${KBN[@]}" -X POST "${KIBANA_URL}/api/actions/connector" -d "$CONN_BODY" \
            | python3 -c "import sys, json; print(json.load(sys.stdin)['id'])")
else
  log "Updating connector ${CONN_ID}"
  # PUT phải bỏ field connector_type_id (Kibana từ chối update)
  PUT_BODY=$(echo "$CONN_BODY" | python3 -c "
import json, sys
d = json.load(sys.stdin)
d.pop('connector_type_id', None)
print(json.dumps(d))
")
  curl "${KBN[@]}" -X PUT "${KIBANA_URL}/api/actions/connector/${CONN_ID}" -d "$PUT_BODY" >/dev/null
fi
log "connector_id=${CONN_ID}"

# --- 2. Rules --------------------------------------------------------------
import_rule() {
  local rule_file=$1
  local name
  name=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['name'])" "$rule_file")
  log "Looking up rule: $name"
  local existing
  existing=$(curl "${KBN[@]}" "${KIBANA_URL}/api/alerting/rules/_find?search_fields=name&search=$(python3 -c 'import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))' "$name")" \
             | python3 -c "
import sys, json
d = json.load(sys.stdin)
for r in d.get('data', []):
    if r['name'] == sys.argv[1]:
        print(r['id']); break
" "$name" || true)

  local body
  body=$(python3 -c "
import json, os, sys
tpl = json.load(open(sys.argv[1]))
# Inject connector id
for a in tpl.get('actions', []):
    if a.get('id') == '\${ALERTER_CONNECTOR_ID}':
        a['id'] = os.environ['CONN_ID']
print(json.dumps(tpl))
" "$rule_file")

  if [[ -z "$existing" ]]; then
    log "Creating rule $name"
    curl "${KBN[@]}" -X POST "${KIBANA_URL}/api/alerting/rule" -d "$body" >/dev/null
  else
    log "Updating rule $name (id=$existing)"
    # PUT cần body khác (không chứa rule_type_id, consumer)
    upd=$(echo "$body" | python3 -c "
import json, sys
d = json.load(sys.stdin)
keep = {'name','tags','schedule','params','actions'}
print(json.dumps({k: v for k, v in d.items() if k in keep}))
")
    curl "${KBN[@]}" -X PUT "${KIBANA_URL}/api/alerting/rule/${existing}" -d "$upd" >/dev/null
  fi
}

export CONN_ID

import_rule "${REPO_ROOT}/kibana/rules/dag_failure_rate_spike.json"
import_rule "${REPO_ROOT}/kibana/rules/hdfs_critical.json"
import_rule "${REPO_ROOT}/kibana/rules/spark_cluster_oom.json"

log "Done. Verify trong Kibana → Stack Management → Rules"
