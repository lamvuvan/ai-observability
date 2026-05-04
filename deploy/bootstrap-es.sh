#!/usr/bin/env bash
# Bootstrap Elasticsearch objects cần thiết cho log ingestion pipeline.
# Thứ tự bắt buộc: ILM → component templates → ingest pipelines → index templates.
#
# Usage:
#   ES_URL=https://es-node-1:9200 ES_USER=admin ES_PASS=xxx ./deploy/bootstrap-es.sh
#
# Idempotent: PUT một object đã tồn tại sẽ overwrite phiên bản mới.

set -euo pipefail

: "${ES_URL:?ES_URL required (e.g. https://es-node-1:9200)}"
: "${ES_USER:?ES_USER required}"
: "${ES_PASS:?ES_PASS required}"

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CURL_OPTS=(-sS -u "${ES_USER}:${ES_PASS}" -H "Content-Type: application/json")

log()  { printf '\033[1;34m[bootstrap]\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31m[bootstrap:error]\033[0m %s\n' "$*" >&2; exit 1; }

put() {
  local name=$1 path=$2 file=$3
  log "PUT ${path}/${name}  ←  ${file}"
  local http_code
  http_code=$(curl "${CURL_OPTS[@]}" -o /tmp/es-response.json -w '%{http_code}' \
              -X PUT "${ES_URL}${path}/${name}" --data-binary "@${file}")
  if [[ "$http_code" != "200" && "$http_code" != "201" ]]; then
    cat /tmp/es-response.json >&2
    fail "Failed (${http_code}) putting ${name}"
  fi
}

# 1) ILM policy
put "logs-30d" "/_ilm/policy" "${REPO_ROOT}/elasticsearch/ilm-policies/logs-30d.json"

# 2) Component templates (common trước, per-service sau)
put "logs-observability-common" "/_component_template" "${REPO_ROOT}/elasticsearch/component-templates/logs-observability-common.json"
for svc in airflow spark hdfs; do
  put "logs-${svc}-fields" "/_component_template" "${REPO_ROOT}/elasticsearch/component-templates/logs-${svc}-fields.json"
done

# 3) Ingest pipelines (phải tồn tại trước khi index template reference)
for svc in airflow spark hdfs; do
  put "logs-${svc}-parse" "/_ingest/pipeline" "${REPO_ROOT}/elasticsearch/ingest-pipelines/logs-${svc}-parse.json"
done

# 4) Index templates (data streams) — log ingestion
for svc in airflow spark hdfs; do
  put "logs-${svc}" "/_index_template" "${REPO_ROOT}/elasticsearch/index-templates/logs-${svc}.json"
done

# 5) RCA reports (Story 2): component template + index template (data stream)
put "rca-reports-fields" "/_component_template" "${REPO_ROOT}/elasticsearch/component-templates/rca-reports-fields.json"
put "rca-reports"        "/_index_template"     "${REPO_ROOT}/elasticsearch/index-templates/rca-reports.json"

# 6) Alerts (Story 3): audit data stream `alerts-events*` + state regular index `alerts-state`
put "alerts-fields"       "/_component_template" "${REPO_ROOT}/elasticsearch/component-templates/alerts-fields.json"
put "alerts-state-fields" "/_component_template" "${REPO_ROOT}/elasticsearch/component-templates/alerts-state-fields.json"
put "alerts-events"       "/_index_template"     "${REPO_ROOT}/elasticsearch/index-templates/alerts.json"
put "alerts-state"        "/_index_template"     "${REPO_ROOT}/elasticsearch/index-templates/alerts-state.json"

log "Done. Verify:"
log "  curl -u \$ES_USER:\$ES_PASS ${ES_URL}/_ilm/policy/logs-30d"
log "  curl -u \$ES_USER:\$ES_PASS ${ES_URL}/_index_template/logs-airflow"
log "  curl -u \$ES_USER:\$ES_PASS ${ES_URL}/_index_template/rca-reports"
log "  curl -u \$ES_USER:\$ES_PASS ${ES_URL}/_index_template/alerts-events"
log "  curl -u \$ES_USER:\$ES_PASS ${ES_URL}/_index_template/alerts-state"
