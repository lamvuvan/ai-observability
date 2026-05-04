#!/usr/bin/env bash
# Benchmark pilot — 48h trên 3 node (1 airflow worker, 1 spark, 1 hdfs datanode).
# Chạy trên 1 node bất kỳ có quyền query ES.
#
# Output:
#   benchmark/results-<date>/
#     latency-airflow.csv
#     latency-spark.csv
#     latency-hdfs.csv
#     ingest-rate.json       # Filebeat monitoring aggregations
#     parse-failures.json    # count docs trong logs-parse-failures
#     cluster-stats-begin.json, cluster-stats-end.json
#     report.md              # generated summary

set -euo pipefail

: "${ES_URL:?ES_URL required}"
: "${ES_USER:?ES_USER required}"
: "${ES_PASS:?ES_PASS required}"
: "${PROBE_LOG_DIR:?PROBE_LOG_DIR required (writeable dir matching Filebeat input glob)}"

DURATION="${DURATION:-172800}"   # 48h
INTERVAL="${INTERVAL:-30}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${REPO_ROOT}/benchmark/results-${STAMP}"
mkdir -p "${OUT}"

log() { printf '\033[1;34m[pilot]\033[0m %s\n' "$*"; }
CURL_OPTS=(-sS -u "${ES_USER}:${ES_PASS}" -H "Content-Type: application/json")

# --- snapshot cluster state trước khi start ---------------------------------
log "Snapshot cluster_stats BEFORE"
curl "${CURL_OPTS[@]}" "${ES_URL}/_cluster/stats" > "${OUT}/cluster-stats-begin.json"

# --- start 3 latency measurements song song --------------------------------
log "Start latency probes (duration=${DURATION}s, interval=${INTERVAL}s)"
python3 "${REPO_ROOT}/benchmark/measure-latency.py" \
  --log-file "${PROBE_LOG_DIR}/airflow/dag_id=probe/run_id=pilot-${STAMP}/task_id=probe/attempt=1.log" \
  --index    "logs-airflow-worker" \
  --duration "${DURATION}" --interval "${INTERVAL}" \
  --out      "${OUT}/latency-airflow.csv" \
  > "${OUT}/latency-airflow.log" 2>&1 &
PID_AF=$!

python3 "${REPO_ROOT}/benchmark/measure-latency.py" \
  --log-file "${PROBE_LOG_DIR}/spark/spark-probe-driver-pilot.out" \
  --index    "logs-spark-driver" \
  --duration "${DURATION}" --interval "${INTERVAL}" \
  --out      "${OUT}/latency-spark.csv" \
  > "${OUT}/latency-spark.log" 2>&1 &
PID_SP=$!

python3 "${REPO_ROOT}/benchmark/measure-latency.py" \
  --log-file "${PROBE_LOG_DIR}/hadoop/hadoop-probe-datanode-pilot.log" \
  --index    "logs-hdfs-datanode" \
  --duration "${DURATION}" --interval "${INTERVAL}" \
  --out      "${OUT}/latency-hdfs.csv" \
  > "${OUT}/latency-hdfs.log" 2>&1 &
PID_HD=$!

log "Probes running: airflow=${PID_AF} spark=${PID_SP} hdfs=${PID_HD}"
wait ${PID_AF} ${PID_SP} ${PID_HD}

# --- collect aggregates -----------------------------------------------------
log "Collect Filebeat ingest rate (last ${DURATION}s)"
curl "${CURL_OPTS[@]}" -X POST "${ES_URL}/.monitoring-beats-*/_search?size=0" -d @- <<EOF > "${OUT}/ingest-rate.json"
{
  "query": {
    "range": { "timestamp": { "gte": "now-${DURATION}s" } }
  },
  "aggs": {
    "by_beat": {
      "terms": { "field": "beats_stats.beat.name", "size": 10 },
      "aggs": {
        "events_total": { "max": { "field": "beats_stats.metrics.libbeat.output.events.acked" } },
        "bytes_total":  { "max": { "field": "beats_stats.metrics.libbeat.output.write.bytes" } }
      }
    }
  }
}
EOF

log "Count parse failures"
curl "${CURL_OPTS[@]}" "${ES_URL}/logs-parse-failures/_count" > "${OUT}/parse-failures.json"

log "Snapshot cluster_stats AFTER"
curl "${CURL_OPTS[@]}" "${ES_URL}/_cluster/stats" > "${OUT}/cluster-stats-end.json"

# --- generate report.md -----------------------------------------------------
cat > "${OUT}/report.md" <<EOF
# Log Pipeline Benchmark — ${STAMP}

- Duration: ${DURATION}s ($(awk "BEGIN{printf \"%.1f\", ${DURATION}/3600}")h)
- Probe interval: ${INTERVAL}s
- ES: ${ES_URL}

## Pass criteria (plan)
- Latency p95 < 30s, p99 < 60s
- Parse failure rate < 1%
- ES CPU delta < 15%

## Raw files
- latency-{airflow,spark,hdfs}.csv  (cột: probe_id, t_written, t_visible, latency_ms, missed)
- ingest-rate.json                  (Filebeat → ES bytes & events)
- parse-failures.json               (doc count trong logs-parse-failures)
- cluster-stats-{begin,end}.json    (CPU, heap, indices size)

## Analysis
Chạy lệnh sau để summary:
\`\`\`
for f in latency-*.csv; do
  echo "=== \$f ==="
  awk -F, 'NR>1 && \$4!="" {print \$4}' \$f | sort -n | awk '
    { a[NR]=\$1 }
    END {
      if (NR==0) { print "no samples"; exit }
      p=function(q) { return a[int(NR*q)] }
      print "count:", NR
      print "p50:  ", a[int(NR*0.50)], "ms"
      print "p95:  ", a[int(NR*0.95)], "ms"
      print "p99:  ", a[int(NR*0.99)], "ms"
      print "max:  ", a[NR], "ms"
    }'
done
\`\`\`

Điền thủ công kết quả pass/fail + findings vào đây sau khi benchmark xong.
EOF

log "Done. Results → ${OUT}"
