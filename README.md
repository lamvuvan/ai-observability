# ai-observability

> AI-driven observability stack cho data warehouse pipeline KiotViet (Airflow + Spark + HDFS):
> ingest log tập trung, LLM tự RCA khi task fail, alert qua Slack/Jira, dashboard Kibana.

[![tests](https://img.shields.io/badge/tests-85%20passed-brightgreen)](#testing)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![status](https://img.shields.io/badge/status-pilot--ready-orange)

---

## Vấn đề & giải pháp

**Vấn đề**: Khi 1 task Airflow fail, on-call engineer phải tự đào log Airflow + Spark + HDFS rải rác trên nhiều node, mất 15–60 phút để xác định root cause. Log lưu local, dễ mất khi rotate. Không có aggregate view của pipeline health.

**Giải pháp**: Stack 4 lớp end-to-end, **Filebeat → Elasticsearch → LLM RCA agent → Slack/Jira → Kibana dashboard**. Mỗi failure tự động sinh structured RCA report (root_cause_category + evidence + suggested_action) trong < 1 phút, đẩy thẳng vào kênh on-call.

---

## Kiến trúc

```
                       ┌─────────────────────────┐
   Airflow workers ──┐ │                         │
   Spark drivers/exec├─┤  Filebeat (per-node)    │
   HDFS NameNode/DN ─┘ │  inputs.d/{role}.yml    │
                       └────────────┬────────────┘
                                    │ Story 1
                                    ▼
                       ┌─────────────────────────┐
                       │  Elasticsearch          │
                       │  data streams logs-*    │
                       │  ILM 7d hot + 23d warm  │
                       └────┬────────────────┬───┘
                            │                │
              query (read)  │                │ index (write)
                            ▼                │
                  ┌─────────────────┐        │
                  │ Kibana          │        │
                  │ Pipeline Health │        │ Story 4
                  │ Overview dashboard       │
                  │ refresh 30s, 24h │       │
                  └─────────────────┘        │
                                             │
   Airflow on_failure_callback ──────────────┤
        push RCATask ──┐                     │
                       ▼                     │
              Redis Stream `rca:tasks`       │
                       │                     │
                       ▼                     │
            ┌──────────────────────┐         │
            │ RCA Worker            │ Story 2 │
            │ - GPT-4o tool-use     │────────►│  data stream
            │ - max 5 turn          │         │  rca-reports
            │ - structured output   │         │
            └──────────┬────────────┘         │
                       │                      │
                       ▼                      │
              Redis Stream `rca:results`      │
                       │                      │
                       ▼                      │
            ┌──────────────────────┐          │
            │ Alerter (Flask)      │ Story 3  │
            │ - Slack #data-alerts │          │
            │ - Jira HIGH/CRITICAL │──────────┤
            │ - dedup 1h cooldown  │          │  data streams
            └──────────────────────┘          │  alerts-events
                                              │  alerts-state
                                              ▼
```

---

## 4 Stories

| # | Story | Status | Key files |
|---|---|---|---|
| 1 | **Log Ingestion Pipeline** — Filebeat → Elasticsearch với schema thống nhất (ECS), ILM 30 ngày, parse pipeline cho Airflow/Spark/HDFS log4j | ✅ | `filebeat/`, `elasticsearch/{component-templates,index-templates,ingest-pipelines,ilm-policies}/`, `deploy/install-filebeat.sh` |
| 2 | **AI Agent Root Cause Analysis** — Airflow `on_failure_callback` push Redis → RCA worker dùng OpenAI GPT-4o tool-use (`search_logs`, `get_dag_run_history`, `get_spark_app_logs`, `get_hdfs_block_events`) → structured RCAReport vào ES | ✅ | `rca/`, `airflow_plugin/`, `tests/test_{schema,callbacks,tools,agent,queue}.py`, `tests/fixtures/rca_eval_dataset.jsonl` |
| 3 | **Proactive Alert → Slack + Jira** — Alerter Flask service consume RCA results + Kibana proactive rules; Slack mọi mức, Jira HIGH/CRITICAL; dedup 1h cooldown | ✅ | `alerter/`, `kibana/{rules,connectors}/`, `tests/test_alerter_*.py` |
| 4 | **Kibana Dashboard Pipeline Health** — Python builder sinh NDJSON → import Kibana, 11-panel dashboard (KPI + DAG status + error trend) refresh 30s | ✅ | `kibana/dashboards/`, `kibana/saved-objects/pipeline-health.ndjson`, `kibana/import-saved-objects.sh` |

---

## Repo layout

```
.
├── CLAUDE.md                 # 4 stories outline (input cho cả project)
├── README.md
├── pyproject.toml            # ai-observability package (rca/ + alerter/)
│
├── schema/log-schema.md      # ECS schema spec cho mọi log
│
├── filebeat/                 # Story 1 — collector configs
│   ├── common.yml
│   └── inputs.d/{airflow,spark,hdfs}.yml
│
├── elasticsearch/            # Story 1 + 2 + 3 — ES setup
│   ├── component-templates/  # logs-*-fields, rca-reports-fields, alerts-fields
│   ├── index-templates/      # 1 per data stream
│   ├── ingest-pipelines/     # logs-{airflow,spark,hdfs}-parse
│   └── ilm-policies/logs-30d.json
│
├── rca/                      # Story 2 — RCA agent (Python package)
│   ├── callbacks.py          # Airflow on_failure_callback (lightweight)
│   ├── queue.py              # Redis Streams wrapper
│   ├── tools.py              # 4 tools cho LLM (search_logs, ...)
│   ├── llm_client.py         # OpenAI tool-use loop
│   ├── prompts/system.md     # RCA methodology prompt
│   ├── agent.py              # Orchestrator
│   ├── storage.py            # Write rca-reports + emit results stream
│   ├── worker.py             # Long-running consumer (systemd entry)
│   └── validation.py         # Replay accuracy harness + human label loop
│
├── airflow_plugin/           # Story 2 — drop-in airflow_local_settings.py
│
├── alerter/                  # Story 3 — Flask service
│   ├── webhook.py            # /alerts/kibana endpoint (HMAC)
│   ├── consumer.py           # Redis Streams consumer (RCA → alerts)
│   ├── router.py             # severity → Slack | Jira logic
│   ├── dedup.py              # 1h cooldown via Redis SETNX + ES state
│   ├── notifiers/{slack,jira}.py
│   └── worker.py
│
├── kibana/                   # Story 3 + 4 — Kibana saved objects
│   ├── connectors/alerter-webhook.json  # Connector config
│   ├── rules/                # 3 proactive rules (DAG fail spike, Spark OOM, HDFS critical)
│   ├── dashboards/           # Story 4 — Python builder
│   │   ├── lens_helpers.py
│   │   ├── dashboard_helper.py
│   │   └── build.py
│   ├── saved-objects/pipeline-health.ndjson  # Generated, committed for diff
│   ├── import-rules.sh
│   └── import-saved-objects.sh
│
├── deploy/                   # Idempotent install scripts + systemd units
│   ├── bootstrap-es.sh       # 1-shot: PUT all ES templates/policies
│   ├── install-filebeat.sh
│   ├── install-rca-worker.sh + rca-worker.service
│   ├── install-alerter.sh    + alerter.service
│   └── RUNBOOK.md            # Filebeat install runbook (Story 1)
│
├── benchmark/                # Story 1 — pilot benchmark
│   ├── run-pilot.sh          # 48h pilot orchestrator
│   └── measure-latency.py    # E2E latency probe
│
├── docs/
│   ├── RCA-RUNBOOK.md        # Story 2 runbook
│   ├── ALERTER-RUNBOOK.md    # Story 3 runbook
│   └── DASHBOARD-GUIDE.md    # Story 4 user guide
│
├── scripts/
│   └── export_session.py     # Dump Claude Code session JSONL → Markdown
│
└── tests/                    # 85 tests (pytest)
    ├── fixtures/rca_eval_dataset.jsonl
    └── test_*.py
```

---

## Quick start

### 0. Pre-requisites
- Linux servers cho Airflow/Spark/HDFS (on-prem) + Python 3.10+ trên RCA & alerter host
- Elasticsearch 8.x cluster đã có sẵn (3 node), Kibana 8.13+
- Redis 6.2+ (cho RCA queue + alerter dedup)
- OpenAI API key (RCA agent)
- Slack webhook URL + Jira API token (alerter)

### 1. Bootstrap Elasticsearch (1 lần)
```bash
ES_URL=https://es-node-1:9200 ES_USER=elastic ES_PASS=$ES_ADMIN_PASS \
  ./deploy/bootstrap-es.sh
```
PUT 1 ILM policy + 6 component templates + 6 index templates + 3 ingest pipelines.

### 2. Story 1 — Filebeat trên từng node
```bash
NODE_ROLE=airflow                              # hoặc spark / hdfs
ES_HOSTS='["https://es-node-1:9200"]'
ES_PASSWORD=$(vault kv get -field=password secret/ai-observability/filebeat_ingest)
sudo -E ./deploy/install-filebeat.sh
```
→ Xem [`deploy/RUNBOOK.md`](deploy/RUNBOOK.md) cho rollout strategy.

### 3. Story 2 — RCA worker
```bash
OPENAI_API_KEY=sk-... \
RCA_ES_PASSWORD=$RCA_ES_PASS \
RCA_REDIS_URL=redis://redis-1:6379/2 \
sudo -E ./deploy/install-rca-worker.sh

# Trên mỗi Airflow worker/scheduler node:
sudo install -m 0644 airflow_plugin/airflow_local_settings.py \
  $AIRFLOW_HOME/config/airflow_local_settings.py
sudo systemctl restart airflow-scheduler airflow-worker
```
→ Xem [`docs/RCA-RUNBOOK.md`](docs/RCA-RUNBOOK.md).

### 4. Story 3 — Alerter
```bash
ALERTER_SLACK_WEBHOOK_URL=https://hooks.slack.com/... \
ALERTER_JIRA_BASE_URL=https://kiotviet.atlassian.net \
ALERTER_JIRA_API_TOKEN=$JIRA_TOKEN \
ALERTER_WEBHOOK_TOKEN=$KIBANA_HMAC_TOKEN \
sudo -E ./deploy/install-alerter.sh

# Import Kibana proactive rules + connector
KIBANA_URL=https://kibana KIBANA_USER=elastic KIBANA_PASS=xxx ./kibana/import-rules.sh
```
→ Xem [`docs/ALERTER-RUNBOOK.md`](docs/ALERTER-RUNBOOK.md).

### 5. Story 4 — Dashboard
```bash
KIBANA_URL=https://kibana KIBANA_USER=elastic KIBANA_PASS=xxx \
  ./kibana/import-saved-objects.sh
# → Kibana → Dashboards → "Pipeline Health Overview"
```
→ Xem [`docs/DASHBOARD-GUIDE.md`](docs/DASHBOARD-GUIDE.md).

---

## Testing

```bash
pip install -e ".[dev]"
pytest                                    # 85 test, ~1s
pytest tests/test_alerter_dedup.py -v     # focus 1 module
```

| Test file | Focus | # |
|---|---|---|
| `test_schema.py` | RCAReport/RCATask invariants | 6 |
| `test_callbacks.py` | Airflow callback robustness | 4 |
| `test_tools.py` | RCA tools — ES query body + arg validation | 7 |
| `test_agent.py` | Agent end-to-end với LLM mock | 2 |
| `test_queue.py` | Redis Streams wrapper (fakeredis) | 3 |
| `test_alerter_*.py` | 6 alerter modules: schema, sources, dedup, router, notifiers, processor, webhook | 42 |
| `test_dashboard_builder.py` | Kibana NDJSON builder + grid invariants | 21 |

Validation accuracy cho RCA agent:
```bash
rca-validate replay --dataset tests/fixtures/rca_eval_dataset.jsonl --min-accuracy 0.7
rca-validate label --since 7d --limit 20    # human-in-the-loop labeling
```

---

## Documentation

| Doc | Đối tượng | Nội dung |
|---|---|---|
| [`schema/log-schema.md`](schema/log-schema.md) | Tất cả | ECS schema spec — namespace airflow/spark/hdfs |
| [`deploy/RUNBOOK.md`](deploy/RUNBOOK.md) | DevOps | Filebeat rollout (Story 1): bootstrap → cài per-node → troubleshoot |
| [`docs/RCA-RUNBOOK.md`](docs/RCA-RUNBOOK.md) | DevOps + Data | RCA worker setup + Airflow callback + ops + cost monitoring |
| [`docs/ALERTER-RUNBOOK.md`](docs/ALERTER-RUNBOOK.md) | DevOps + on-call | Slack/Jira routing, severity rules, dedup, troubleshoot |
| [`docs/DASHBOARD-GUIDE.md`](docs/DASHBOARD-GUIDE.md) | Data + on-call | Đọc dashboard, query patterns, drill xuống RCA |

---

## Configuration

Mọi service đọc env vars qua `pydantic-settings` (xem `rca/config.py`, `alerter/config.py`).

**Secrets** (KHÔNG commit, lưu Vault):
- `OPENAI_API_KEY`
- `ES_PASSWORD` (cho cả `filebeat_ingest`, `rca_agent`, `alerter` users — tách user khác nhau)
- `ALERTER_SLACK_WEBHOOK_URL`, `ALERTER_JIRA_API_TOKEN`, `ALERTER_WEBHOOK_TOKEN`

**Cluster labels**:
- `RCA_CLUSTER_LABEL=kv-dwh-prod` (mặc định) — đính vào mọi log/RCA report/alert event để filter dashboard.

---

## Stack version

| Component | Version | Lý do |
|---|---|---|
| Filebeat | 8.13.4 | match Elasticsearch 8.x |
| Elasticsearch / Kibana | 8.13+ | data streams + Lens 8.x format |
| Python | 3.10+ | type hints `X \| Y`, structural pattern matching |
| OpenAI SDK | ≥1.40 | `chat.completions` với tools + `beta.chat.completions.parse` (structured output) |
| Redis | ≥6.2 | XAUTOCLAIM cho stale message reclaim |
| Airflow | ≥2.7 | `on_failure_callback` context có `dag_run`, `task` |

---

## Roadmap (sau 4 stories)

- [ ] Multi-tenancy (`labels.cluster` filter sẵn, chỉ cần thêm route)
- [ ] Cost circuit breaker — skip RCA nếu cùng dag+task fail >5 lần/h
- [ ] Auto-resolve incident khi DAG retry success → đóng Jira ticket
- [ ] RCA-Insights dashboard (cost token theo DAG, accuracy trend)
- [ ] Spark application_id correlation từ Airflow log (SparkSubmitOperator hint)

---

## License

Internal — KiotViet Data Platform.
