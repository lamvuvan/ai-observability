#!/usr/bin/env bash
# Import dashboard "Pipeline Health Overview" + visualizations + data views.
# Idempotent: dùng `?overwrite=true` → re-import = update theo deterministic IDs.
#
# Usage:
#   KIBANA_URL=https://kibana.kv-dwh-prod \
#   KIBANA_USER=elastic KIBANA_PASS=xxx \
#   ./kibana/import-saved-objects.sh

set -euo pipefail

: "${KIBANA_URL:?KIBANA_URL required}"
: "${KIBANA_USER:?KIBANA_USER required}"
: "${KIBANA_PASS:?KIBANA_PASS required}"

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NDJSON="${REPO_ROOT}/kibana/saved-objects/pipeline-health.ndjson"

log() { printf '\033[1;34m[kibana-import-so]\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31m[kibana-import-so:error]\033[0m %s\n' "$*" >&2; exit 1; }

# 1. Re-generate NDJSON (đảm bảo ăn theo source code mới nhất)
log "Generating NDJSON…"
PYTHONPATH="$REPO_ROOT" python3 -m kibana.dashboards.build > "$NDJSON"
nlines=$(wc -l < "$NDJSON")
[[ "$nlines" -lt 5 ]] && fail "NDJSON quá ngắn ($nlines lines), build có lỗi?"
log "Generated $nlines lines → $NDJSON"

# 2. POST tới Kibana saved_objects/_import endpoint với overwrite
log "Importing to ${KIBANA_URL}…"
http_code=$(curl -sS -u "${KIBANA_USER}:${KIBANA_PASS}" \
  -H "kbn-xsrf: true" \
  -X POST "${KIBANA_URL}/api/saved_objects/_import?overwrite=true&createNewCopies=false" \
  --form file=@"${NDJSON}" \
  -o /tmp/kibana-import-result.json -w '%{http_code}')

cat /tmp/kibana-import-result.json | python3 -m json.tool || true
echo

if [[ "$http_code" != "200" ]]; then
  fail "Import failed (HTTP $http_code)"
fi

# Parse summary
python3 -c "
import json, sys
data = json.load(open('/tmp/kibana-import-result.json'))
if not data.get('success'):
    print('❌ Some imports failed:')
    for e in data.get('errors', []):
        print(f'  - {e.get(\"type\")}/{e.get(\"id\")}: {e.get(\"error\", {}).get(\"type\", \"unknown\")}')
    sys.exit(1)
print(f'✅ Imported {data.get(\"successCount\", 0)} saved objects')
" || fail "Import had errors"

log "Done. Open dashboard:"
log "  ${KIBANA_URL}/app/dashboards#/list?s=Pipeline%20Health"
