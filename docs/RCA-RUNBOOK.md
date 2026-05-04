# RCA Agent — Runbook (Story 2)

**Đối tượng**: data platform engineer triển khai/vận hành RCA agent.
**Tiền đề**: Story 1 đã ingest log Airflow/Spark/HDFS vào Elasticsearch (data streams `logs-airflow-*`, `logs-spark-*`, `logs-hdfs-*`).

```
Airflow task fail
    │ on_failure_callback (rca.callbacks.airflow_on_failure_callback)
    ▼
Redis Stream "rca:tasks"  (consumer group "rca-workers")
    │
    ▼
RCA Worker (rca.worker)
    ├─ pre-fetch task log từ ES (last 200 dòng quanh fail)
    ├─ render system + user prompt
    ├─ OpenAI GPT-4o tool-use loop (max 5 turn)
    │     tools: search_logs, get_dag_run_history,
    │            get_spark_app_logs, get_hdfs_block_events
    ├─ final structured output → RCAReport (pydantic)
    ├─ ES data stream "rca-reports"          (cho Story 4 dashboard)
    └─ Redis Stream "rca:results"            (cho Story 3 alerting)
```

---

## 0. Pre-requisites

| Hạng mục | Yêu cầu |
|---|---|
| Story 1 đã chạy | `logs-airflow-*` có doc <60s sau khi task fail |
| Redis | Cluster Redis 6.2+ (vì dùng XAUTOCLAIM); có thể tái dùng broker Celery của Airflow nhưng **dùng DB khác** (vd db=2) |
| OpenAI API key | Quota đủ ~50k token/ngày (~$0.50/ngày ở 10 RCA/ngày) |
| ES user `rca_agent` | Read `logs-*`, write `rca-reports*`. Xem §1.1 |
| 1 node chạy worker | Python 3.10+, 1 vCPU + 512MB RAM dư đủ |
| Airflow worker/scheduler nodes | Cài `ai-observability[airflow]` package + drop `airflow_local_settings.py` |

---

## 1. Bootstrap (1 lần)

### 1.1. Tạo ES user `rca_agent` + role

```bash
curl -u elastic:$ES_ADMIN_PASS -X POST "$ES_URL/_security/role/rca_agent" \
  -H 'Content-Type: application/json' -d '{
    "cluster": ["monitor"],
    "indices": [
      { "names": ["logs-airflow-*","logs-spark-*","logs-hdfs-*"],
        "privileges": ["read","view_index_metadata"] },
      { "names": ["rca-reports","rca-reports*"],
        "privileges": ["create_doc","create_index","auto_configure","view_index_metadata","write"] }
    ]
  }'

curl -u elastic:$ES_ADMIN_PASS -X POST "$ES_URL/_security/user/rca_agent" \
  -H 'Content-Type: application/json' -d "{
    \"password\": \"$RCA_ES_PASSWORD\",
    \"roles\": [\"rca_agent\"]
  }"
```

### 1.2. PUT `rca-reports` data stream template

```bash
cd /opt/ai-observability
ES_URL=https://es-node-1:9200 ES_USER=elastic ES_PASS=$ES_ADMIN_PASS \
  ./deploy/bootstrap-es.sh
# bootstrap-es.sh đã include rca-reports (xem step 5 trong script)
```

Verify:
```bash
curl -u $ES_USER:$ES_PASS $ES_URL/_index_template/rca-reports | jq '.index_templates[0].index_template.composed_of'
# kỳ vọng: ["rca-reports-fields"]
```

### 1.3. Đảm bảo Redis stream tồn tại

Stream được auto-tạo khi `XADD` đầu tiên. Tạo consumer group:
```bash
redis-cli -u $RCA_REDIS_URL XGROUP CREATE rca:tasks rca-workers '$' MKSTREAM
# (worker sẽ tự gọi `ensure_group()` nhưng tạo trước cho yên tâm)
```

---

## 2. Cài RCA worker

Trên 1 node Linux có Python 3.10+:

```bash
git clone <repo> /tmp/ai-observability
cd /tmp/ai-observability

OPENAI_API_KEY=sk-... \
RCA_ES_PASSWORD=$(vault kv get -field=password secret/ai-observability/rca_agent) \
RCA_REDIS_URL=redis://redis-1.kv-dwh-prod:6379/2 \
RCA_ES_HOSTS=https://es-node-1:9200,https://es-node-2:9200,https://es-node-3:9200 \
RCA_OPENAI_MODEL=gpt-4o-2024-08-06 \
sudo -E ./deploy/install-rca-worker.sh
```

Script sẽ:
1. Tạo system user `rca` + dir `/opt/ai-observability`, `/var/log/rca-worker`
2. Sync code, tạo venv, `pip install -e .`
3. Ghi `/etc/default/rca-worker` (mode 0600 vì chứa OPENAI_API_KEY)
4. Cài `rca-worker.service` systemd unit
5. `enable --now`

Verify:
```bash
systemctl status rca-worker --no-pager
journalctl -u rca-worker -n 50 --no-pager
# Kỳ vọng dòng: "RCA worker started. consumer=rca-workers/rca-worker-<host> stream=rca:tasks model=gpt-4o-..."
```

Multiple workers? Set `RCA_REDIS_CONSUMER_NAME` khác nhau trên mỗi node — Redis consumer group sẽ tự load-balance.

---

## 3. Cài Airflow callback (cluster-wide)

Trên mỗi Airflow worker + scheduler node:

### 3.1. Cài Python package nhẹ
```bash
sudo -u airflow $AIRFLOW_HOME/.venv/bin/pip install \
  "ai-observability[airflow] @ git+https://git.kiotviet.com/data/ai-observability.git"
# Kéo về redis + structlog + pydantic, không kéo openai/elasticsearch
```

### 3.2. Drop `airflow_local_settings.py`
```bash
sudo install -m 0644 -o airflow -g airflow \
  /tmp/ai-observability/airflow_plugin/airflow_local_settings.py \
  $AIRFLOW_HOME/config/airflow_local_settings.py
```

### 3.3. Set env vars trên worker/scheduler
Edit `/etc/default/airflow` (hoặc systemd EnvironmentFile):
```bash
RCA_REDIS_URL=redis://redis-1.kv-dwh-prod:6379/2
RCA_REDIS_STREAM_TASKS=rca:tasks
RCA_CLUSTER_LABEL=kv-dwh-prod
RCA_ENV_LABEL=prod
```

### 3.4. Restart Airflow scheduler/worker
```bash
sudo systemctl restart airflow-scheduler airflow-worker
```

### 3.5. Smoke test
Trigger 1 DAG có task `BashOperator` chạy `exit 1`:
```bash
airflow dags trigger rca_smoke_test
sleep 60
redis-cli -u $RCA_REDIS_URL XLEN rca:tasks       # > 0
redis-cli -u $RCA_REDIS_URL XLEN rca:results     # > 0 sau khi worker xong
curl -u $ES_USER:$ES_PASS "$ES_URL/rca-reports/_search?size=1&pretty" \
  -H 'Content-Type: application/json' -d '{"sort":[{"@timestamp":"desc"}]}' \
  | jq '.hits.hits[0]._source | {rca_id,dag_id,task_id,root_cause_category,severity,confidence,summary}'
```

---

## 4. Validate accuracy

### 4.1. Replay test trên dataset offline
```bash
cd /opt/ai-observability
.venv/bin/rca-validate replay --dataset tests/fixtures/rca_eval_dataset.jsonl --min-accuracy 0.7
```
Kỳ vọng category accuracy ≥ 70% trên 4 case seed. Tăng dataset bằng mode `label`.

### 4.2. Human label loop
```bash
.venv/bin/rca-validate label --since 7d --limit 20 --labeler $(whoami)
```
Lệnh interactive: in mỗi RCA report chưa label, ask user chọn category đúng → write field `validation.*` vào ES doc. Dùng để mở rộng eval dataset.

### 4.3. Đo trend accuracy theo tuần
```bash
curl -sS -u $ES_USER:$ES_PASS "$ES_URL/rca-reports/_search?size=0" \
  -H 'Content-Type: application/json' -d '{
    "query": { "exists": { "field": "validation.human_label" } },
    "aggs": {
      "weekly": {
        "date_histogram": { "field": "@timestamp", "calendar_interval": "week" },
        "aggs": {
          "accuracy": { "avg": { "field": "validation.human_correct" } }
        }
      }
    }
  }' | jq '.aggregations.weekly.buckets'
```

---

## 5. Operating manual

### 5.1. Theo dõi hàng ngày
| Metric | Lệnh | Healthy |
|---|---|---|
| Stream backlog | `redis-cli XLEN rca:tasks` − `XPENDING rca:tasks rca-workers IDLE 0` | < 5 |
| Pending stale | `XPENDING rca:tasks rca-workers IDLE 600000` | 0 |
| RCA reports/day | `GET rca-reports/_count?q=@timestamp:[now-1d TO now]` | tương đương số task fail/day |
| Avg latency | aggregation `avg(latency_ms)` trên `rca-reports` | < 30000ms |
| Avg cost token | aggregation `avg(prompt_tokens + completion_tokens)` × $/1k | track theo tháng |

### 5.2. Worker không pull job
1. Check service: `systemctl status rca-worker`
2. Check consumer group: `redis-cli XINFO GROUPS rca:tasks` → `consumers > 0`, `last-delivered-id` increment
3. Check OpenAI: `journalctl -u rca-worker | grep -i 'rate\|timeout\|api'`

### 5.3. RCA bị stuck
```bash
# Pending message > 10 phút sẽ tự reclaim mỗi 60s; nếu reclaim cũng fail → manual:
redis-cli XPENDING rca:tasks rca-workers - + 10
redis-cli XACK rca:tasks rca-workers <msg_id>   # discard
# hoặc redeliver:
redis-cli XCLAIM rca:tasks rca-workers <new_consumer> 0 <msg_id>
```

### 5.4. Hot-reload prompt
Sửa `rca/prompts/system.md` → push qua rsync → `systemctl restart rca-worker`. Không cần rebuild package vì `pip install -e .` (editable). Tác động ngay với task tiếp theo.

### 5.5. Đổi model
Edit `/etc/default/rca-worker`: `RCA_OPENAI_MODEL=gpt-4o-mini-...` → `systemctl restart rca-worker`. Đổi model có thể giảm chất lượng RCA — chạy `rca-validate replay` trước khi switch hẳn.

### 5.6. Cost runaway
Thấy token tăng đột ngột:
```bash
# Top spending DAG trong 24h
curl -sS -u $ES_USER:$ES_PASS "$ES_URL/rca-reports/_search?size=0" \
  -d '{
    "query":{"range":{"@timestamp":{"gte":"now-1d"}}},
    "aggs":{"by_dag":{"terms":{"field":"dag_id","size":10},
      "aggs":{"tokens":{"sum":{"field":"prompt_tokens"}}}}}
  }' | jq '.aggregations.by_dag.buckets'
```
Nếu 1 DAG chiếm >50% token → có thể có failure loop, suggest đặt circuit breaker (vd skip RCA nếu cùng dag+task fail >5 lần/h — TBD trong Story 3).

---

## 6. Disable / rollback

### 6.1. Tắt RCA toàn cluster
```bash
sudo systemctl stop rca-worker
# Airflow callback vẫn chạy nhưng XADD vào Redis có thể fail nếu Redis cũng down — callback nuốt error.
```

### 6.2. Gỡ callback khỏi Airflow
```bash
sudo rm $AIRFLOW_HOME/config/airflow_local_settings.py
sudo systemctl restart airflow-scheduler airflow-worker
```

### 6.3. Xoá data
```bash
# Stop ingestion trước, sau đó:
curl -u $ES_USER:$ES_PASS -X DELETE $ES_URL/_data_stream/rca-reports
redis-cli DEL rca:tasks rca:results
```

---

## 7. FAQ

**Q: Tại sao không gọi LLM trực tiếp trong on_failure_callback?**
A: Callback chạy trong Airflow worker context — gọi LLM 5–30s sẽ block scheduler heartbeat, dễ gây retry storm. Async qua queue cho phép retry RCA độc lập, scale worker theo nhu cầu, và RCA fail không ảnh hưởng task fail log.

**Q: Tool budget 5 turn có đủ không?**
A: Trên 4 case seed, GPT-4o thường dùng 1–3 tool. 5 là cap an toàn để tránh runaway cost (xem `RCA_OPENAI_MAX_TOOL_TURNS` trong `rca/config.py` để tune).

**Q: Tại sao chọn data stream `rca-reports` thay vì alias?**
A: Data stream tự rollover theo ILM `logs-30d` (đã có sẵn từ Story 1), append-only mapping, hợp với RCA report là immutable.

**Q: Validation field (`validation.human_label`) ghi vào doc gốc — có làm phá ILM warm phase không?**
A: Không, ILM warm chuyển sau 7d. Human labeling thường trong 1–2d đầu, vẫn ở hot phase. Nếu label sau 7d → ES update vẫn work nhưng tốn IO warm tier.

---

## Tham chiếu

- Schema document: [`schema/log-schema.md`](../schema/log-schema.md), [`rca/schema.py`](../rca/schema.py)
- System prompt: [`rca/prompts/system.md`](../rca/prompts/system.md)
- Eval dataset: [`tests/fixtures/rca_eval_dataset.jsonl`](../tests/fixtures/rca_eval_dataset.jsonl)
- ES template RCA: [`elasticsearch/index-templates/rca-reports.json`](../elasticsearch/index-templates/rca-reports.json)
- Filebeat runbook (tiền đề Story 1): [`deploy/RUNBOOK.md`](../deploy/RUNBOOK.md)
