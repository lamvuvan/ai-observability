# Alerter — Runbook (Story 3)

**Đối tượng**: data platform / SRE engineer triển khai và vận hành Slack/Jira alerting cho AI observability stack.
**Tiền đề**: Story 1 (log → ES) + Story 2 (RCA worker emit `rca:results`) đã chạy.

```
┌────────────────────────────────┐    ┌────────────────────────────────┐
│ RCA Worker (Story 2)           │    │ Kibana alerting rules          │
│   emit RCAResultEvent          │    │   3 rule: DAG spike, HDFS,     │
│   → Redis stream `rca:results` │    │   Spark OOM cluster-wide       │
└──────────────┬─────────────────┘    └──────────┬─────────────────────┘
               │                                 │ POST /webhook/proactive
               │ XREADGROUP                      │ Bearer token
               ▼                                 ▼
        ┌───────────────────────────────────────────────┐
        │              alerter (1 service)              │
        │  ┌─────────────┐  ┌─────────────────────────┐ │
        │  │ Sources     │→ │ AlertProcessor          │ │
        │  │ normalizer  │  │  router → dedup → notify│ │
        │  └─────────────┘  └────────┬────────────────┘ │
        │                            │                  │
        │     ┌──────────────┬───────┴──────┬─────────┐ │
        │     ▼              ▼              ▼         ▼ │
        │   Slack         Jira          ES audit   ES state│
        │   webhook    REST v3 ADF    alerts-events alerts-state│
        └───────────────────────────────────────────────┘
```

---

## 0. Pre-requisites

| Item | Yêu cầu |
|---|---|
| Story 1 + 2 đã chạy | `rca-reports-*` có doc, Redis stream `rca:results` có message |
| Slack | Incoming webhook đã tạo cho channel `#data-alerts`, copy URL |
| Jira | Atlassian Cloud account + API token (https://id.atlassian.com/manage-profile/security/api-tokens), user phải có quyền **Create Issue** trên project DATA |
| ES user `alerter_writer` | Read `rca-reports-*`; write `alerts-events*` + `alerts-state` |
| Kibana ≥ 8.x | Có Kibana Alerting (Basic license đủ) |
| Node | Python 3.10+, mở port 8088 inbound từ Kibana |

---

## 1. Bootstrap (1 lần)

### 1.1. Tạo ES user + role

```bash
curl -u elastic:$ES_ADMIN_PASS -X POST "$ES_URL/_security/role/alerter_writer" \
  -H 'Content-Type: application/json' -d '{
    "cluster": ["monitor"],
    "indices": [
      { "names": ["rca-reports*"], "privileges": ["read","view_index_metadata"] },
      { "names": ["alerts-events*","alerts-state"],
        "privileges": ["create_doc","create_index","auto_configure","view_index_metadata","write","read","manage"] }
    ]
  }'

curl -u elastic:$ES_ADMIN_PASS -X POST "$ES_URL/_security/user/alerter_writer" \
  -d "{\"password\": \"$ALERTER_ES_PASSWORD\", \"roles\": [\"alerter_writer\"]}"
```

### 1.2. PUT ES templates
```bash
cd /opt/ai-observability
ES_URL=https://es-node-1:9200 ES_USER=elastic ES_PASS=$ES_ADMIN_PASS ./deploy/bootstrap-es.sh
# bootstrap-es.sh đã include alerts-events + alerts-state ở step 6
```

Verify:
```bash
curl -u $ES_USER:$ES_PASS $ES_URL/_index_template/alerts-events | jq '.index_templates[0].index_template.composed_of'
# expected: ["alerts-fields"]
curl -u $ES_USER:$ES_PASS $ES_URL/_index_template/alerts-state | jq '.index_templates[0].index_template.composed_of'
# expected: ["alerts-state-fields"]
```

### 1.3. Tạo Slack incoming webhook
Slack workspace admin tạo webhook tới `#data-alerts` → URL dạng `https://hooks.slack.com/services/T0.../B0.../...`. Lưu vào Vault.

### 1.4. Tạo Jira API token
Atlassian → Profile → Security → API tokens → Create. Token dùng cùng email login (HTTP Basic auth).

### 1.5. Sinh webhook token cho Kibana → alerter
```bash
ALERTER_WEBHOOK_TOKEN=$(openssl rand -hex 32)
echo "$ALERTER_WEBHOOK_TOKEN" > /tmp/alerter-webhook.token  # lưu Vault
```

---

## 2. Cài alerter service

Trên 1 node (có thể chung node với RCA worker):

```bash
ALERTER_SLACK_WEBHOOK_URL='https://hooks.slack.com/services/T.../B.../X' \
ALERTER_JIRA_BASE_URL='https://kiotviet.atlassian.net' \
ALERTER_JIRA_EMAIL='ai-bot@kiotviet.com' \
ALERTER_JIRA_API_TOKEN=$(vault kv get -field=token secret/jira/api-bot) \
ALERTER_JIRA_PROJECT_KEY=DATA \
ALERTER_JIRA_ISSUE_TYPE=Bug \
ALERTER_WEBHOOK_TOKEN=$(cat /tmp/alerter-webhook.token) \
ALERTER_ES_PASSWORD=$(vault kv get -field=password secret/ai-observability/alerter_writer) \
ALERTER_KIBANA_BASE_URL='https://kibana.kv-dwh-prod' \
RCA_REDIS_URL=redis://redis-1.kv-dwh-prod:6379/0 \
sudo -E ./deploy/install-alerter.sh
```

Script:
1. Tạo system user `alerter`
2. Sync repo → venv → `pip install -e .[dev]` + gunicorn
3. Ghi `/etc/default/alerter` (mode 0600)
4. Cài systemd unit `alerter.service` (gunicorn 2 worker, mỗi worker 1 thread Redis consumer)
5. `enable --now`

Verify:
```bash
systemctl status alerter --no-pager
curl -sS http://$(hostname -s):8088/healthz   # → {"status":"ok"}
curl -sS -u $ES_USER:$ES_PASS http://$(hostname -s):8088/readyz  # check ES + Redis connection
journalctl -u alerter -n 50 --no-pager        # see "alerter_wsgi_app_ready"
```

---

## 3. Cài Kibana alerting rules

### 3.1. Verify Kibana có alerting feature
```bash
curl -u $KIBANA_USER:$KIBANA_PASS $KIBANA_URL/api/alerting/rule_types | jq '.[] | .id' | grep es-query
# expected: ".es-query"
```

### 3.2. Import 3 rule + connector

```bash
KIBANA_URL=https://kibana.kv-dwh-prod \
KIBANA_USER=elastic KIBANA_PASS=$KIBANA_ADMIN_PASS \
ALERTER_WEBHOOK_URL=http://alerter.internal:8088/webhook/proactive \
ALERTER_WEBHOOK_TOKEN=$(cat /tmp/alerter-webhook.token) \
./kibana/import-rules.sh
```

Script tạo:
- Connector "ai-observability alerter webhook" (URL + Authorization header)
- Rule "DAG failure rate spike" (5m schedule, 30m window, ≥5 errors per dag)
- Rule "HDFS NameNode safe mode or dead DataNode" (1m schedule, 5m window, CRITICAL)
- Rule "Spark cluster-wide OOM pressure" (5m schedule, 10m window, ≥5 events)

Idempotent — chạy lại sẽ update.

### 3.3. Verify rules đang Active

Kibana → Stack Management → Rules → tìm tag `ai-observability`:
- Status `OK` (chưa fire) hoặc `Active` (đang fire)
- Last run < interval

---

## 4. Severity routing — chốt với user

| Severity | Slack | Jira | Slack mention | Jira priority |
|----------|-------|------|---------------|---------------|
| CRITICAL | ✅    | ✅   | `<!here>`     | Highest       |
| HIGH     | ✅    | ✅   | —             | High          |
| MEDIUM   | ✅    | ❌   | —             | —             |
| LOW      | ❌    | ❌   | —             | (chỉ ghi audit ES `alerts-events`) |

**Dedup cooldown**: 1h. Trong cửa sổ này, fire lặp lại sẽ:
- Slack: post follow-up vào thread cũ (nếu webhook app có scope `chat:write`)
- Jira: comment vào ticket cũ thay vì tạo ticket mới
- Audit doc trong `alerts-events` có `is_continuation=true`

Nếu Jira comment fail vì 404 (ticket bị xoá/move) → fallback create ticket mới.

---

## 5. Smoke test end-to-end

### 5.1. Reactive (RCA → alert)
Trigger 1 DAG fail có chủ đích. Sau ~30s:
```bash
# Stream rca:results phải có message mới
redis-cli -u $RCA_REDIS_URL XLEN rca:results

# Slack #data-alerts có message với button "View RCA in Kibana"
# Jira project DATA có ticket mới với label `severity-high`, `category-...`
# ES audit:
curl -sS -u $ES_USER:$ES_PASS "$ES_URL/alerts-events/_search?size=1&pretty" \
  -H 'Content-Type: application/json' \
  -d '{"sort":[{"@timestamp":"desc"}],"query":{"term":{"source":"rca"}}}'
```

### 5.2. Continuation (cùng DAG fail lần 2 trong 1h)
Chạy lại task fail. Sau ~30s:
- Slack: KHÔNG post message mới (hoặc post vào thread cũ nếu webhook hỗ trợ)
- Jira: ticket cũ có comment "Continuation, severity=HIGH …"
- ES `alerts-events` có doc mới với `is_continuation=true`
- ES `alerts-state/_doc/rca:dag=...:cat=...` có `fire_count` tăng

### 5.3. Proactive (Kibana → alert)
Inject log lỗi giả vào Airflow log để rule "DAG failure rate spike" fire:
```bash
for i in $(seq 1 10); do
  echo "[2026-04-21T03:15:0${i}+00:00] {airflow.task} ERROR - synthetic" \
    >> /opt/airflow/logs/dag_id=etl_synthetic/run_id=test/task_id=t/attempt=1.log
done
# Đợi rule schedule (5 phút) → alert tới Slack `[Proactive] DAG failure rate spike`
```

---

## 6. Operating manual

### 6.1. Theo dõi hàng ngày

| Metric | Truy vấn | Healthy |
|---|---|---|
| Stream rca:results backlog | `redis-cli XLEN rca:results - XPENDING ... IDLE 0` | < 5 |
| Pending stale | `redis-cli XPENDING rca:results alerter-workers IDLE 600000` | 0 |
| Alert rate (24h) | `GET alerts-events/_count?q=@timestamp:[now-1d TO now]` | tương đương #task fail/day |
| Slack/Jira success rate | aggregate `channels_succeeded` vs `channels_attempted` | > 99% |
| Open dedup states | `GET alerts-state/_count?q=state:OPEN` | tăng dần thì OK; nếu ngừng tăng có thể stale |

### 6.2. Slack hết hoạt động (webhook bị revoke)
Symptom: `journalctl -u alerter | grep slack_http_4`. Action:
1. Tạo webhook mới
2. Update `/etc/default/alerter`: `ALERTER_SLACK_WEBHOOK_URL=...`
3. `systemctl restart alerter`

Trong lúc Slack down: Jira vẫn hoạt động (notifier độc lập, lỗi 1 channel không block channel khác).

### 6.3. Jira ticket spam
Nếu cùng 1 dedup_key tạo nhiều ticket trong cùng cooldown:
```bash
# Check state
redis-cli GET "alert_dedup:rca:dag=X:task=Y:cat=resource_exhaustion"
# Nếu key không tồn tại nhưng vẫn create mới → kiểm tra Redis maxmemory-policy không phải allkeys-lru evict quá nhanh.
# Quick fix: tăng `ALERTER_DEDUP_COOLDOWN_SECONDS=7200` trong /etc/default/alerter, restart.
```

### 6.4. Tạm tắt 1 channel cho deploy/maintenance
```bash
# Tắt Jira
sudo sed -i 's/^ALERTER_JIRA_DRY_RUN=.*/ALERTER_JIRA_DRY_RUN=true/' /etc/default/alerter \
  || echo 'ALERTER_JIRA_DRY_RUN=true' | sudo tee -a /etc/default/alerter
sudo systemctl restart alerter
# Bật lại: set false hoặc xoá dòng
```

Audit doc vẫn ghi nhận `skip_reason=jira_dry_run` để truy vết.

### 6.5. Đóng dedup state thủ công (resolved)
```bash
# Khi incident closed, đóng state để fire mới mở ticket mới ngay (không chờ cooldown)
curl -sS -u $ES_USER:$ES_PASS -X POST $ES_URL/alerts-state/_update/<dedup_key> \
  -H 'Content-Type: application/json' \
  -d '{"doc":{"state":"CLOSED"}}'
redis-cli DEL "alert_dedup:<dedup_key>"
```

### 6.6. Replay alerts từ ES (forensics)
```bash
curl -sS -u $ES_USER:$ES_PASS "$ES_URL/alerts-events/_search?size=20&pretty" \
  -H 'Content-Type: application/json' \
  -d '{
    "sort":[{"@timestamp":"desc"}],
    "query":{"bool":{"filter":[
      {"term":{"dag_id":"etl_sales_daily"}},
      {"range":{"@timestamp":{"gte":"now-7d"}}}
    ]}}
  }'
```

---

## 7. Rollback / disable

### 7.1. Tắt toàn bộ alerter
```bash
sudo systemctl stop alerter
# RCA worker vẫn ghi rca:results → sau khi alerter start lại, Redis consumer group sẽ pick up.
```

### 7.2. Tắt Kibana proactive rules
Kibana UI → Stack Management → Rules → bulk disable. Hoặc:
```bash
for id in $(curl -sS -u $KIBANA_USER:$KIBANA_PASS "$KIBANA_URL/api/alerting/rules/_find?search=ai-observability" | jq -r '.data[].id'); do
  curl -sS -u $KIBANA_USER:$KIBANA_PASS -X POST "$KIBANA_URL/api/alerting/rule/$id/_disable" -H "kbn-xsrf: true"
done
```

### 7.3. Xóa toàn bộ data alerter
```bash
curl -u $ES_USER:$ES_PASS -X DELETE $ES_URL/_data_stream/alerts-events
curl -u $ES_USER:$ES_PASS -X DELETE $ES_URL/alerts-state
redis-cli --scan --pattern 'alert_dedup:*' | xargs redis-cli DEL
```

---

## 8. FAQ

**Q: Tại sao không dùng Kibana native Slack/Jira connector?**
A: Mỗi proactive rule gửi trực tiếp sẽ:
- Trùng với RCA reactive (cùng DAG fail → 2 alert)
- Không dedup giữa 2 path
- Khó comment vào ticket cũ (Kibana action template không có state)
- Khó test (mỗi rule là 1 "service")

Một service trung gian nhỏ giải quyết cả 4 vấn đề.

**Q: Một worker đủ không hay cần nhiều worker HA?**
A: Volume <10 alert/h, gunicorn 2 worker thừa. Khi cần HA: chạy 2 instance trên 2 node, đặt sau load balancer + Redis consumer group tự load-balance — không cần code thay đổi.

**Q: Có race condition khi 2 worker xử lý cùng dedup_key không?**
A: Có khả năng nhỏ. Mitigations:
- Redis `SET NX TTL` là atomic — chỉ 1 worker thắng cooldown lock, còn lại nhận `False` → comment thay vì create.
- ES `op_type=create` cho audit log đảm bảo không conflict.
- ES `index` cho `alerts-state` là last-write-wins, có thể ghi đè ref cũ trong race nhưng acceptable cho use case này (vẫn point tới ticket cũ).

**Q: Severity của RCA = severity của alert?**
A: Yes — RCA Report có `severity` field do LLM gán. Story 4 dashboard có thể cho phép admin override severity per dag_id sau (out of scope).

---

## Tham chiếu

- Schema: [`alerter/schema.py`](../alerter/schema.py)
- Routing table: [`alerter/router.py`](../alerter/router.py)
- Kibana rules: [`kibana/rules/`](../kibana/rules/)
- Story 1 runbook: [`deploy/RUNBOOK.md`](../deploy/RUNBOOK.md)
- Story 2 runbook: [`docs/RCA-RUNBOOK.md`](RCA-RUNBOOK.md)
