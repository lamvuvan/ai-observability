# Runbook — Cài đặt & cấu hình Filebeat thu thập log Airflow/Spark/HDFS

**Đối tượng:** DevOps/Data Platform engineer chịu trách nhiệm triển khai log pipeline cho cluster `kv-dwh-prod`.
**Thời gian dự kiến:** 30–45 phút cho bootstrap + 5–10 phút/node.
**Scope:** Airflow worker, Spark driver/executor host (YARN NodeManager), HDFS NameNode, HDFS DataNode. Mỗi node cài 1 Filebeat với input tương ứng role.

---

## 0. Pre-requisites

Kiểm tra trước khi bắt đầu:

| Hạng mục | Yêu cầu | Cách verify |
|---|---|---|
| OS | Linux systemd (Ubuntu 20.04+ / RHEL 8+ / CentOS 7+) | `systemctl --version` |
| Quyền | `sudo` trên target node | `sudo -v` |
| Mạng | Node → ES HTTPS (port 9200) open | `curl -sSI https://es-node-1:9200` |
| Disk | ≥ 2GB free cho Filebeat queue + log buffer | `df -h /var` |
| ES credentials | User `filebeat_ingest` có role `filebeat_writer` + `monitoring_user` | Bước 1.2 |
| Repo code | Clone về `/opt/ai-observability` trên node deploy | `git clone ...` |
| CA cert (nếu ES dùng cert nội bộ) | `/etc/pki/ca-trust/source/anchors/es-ca.crt` được trust | `openssl s_client -connect es-node-1:9200 -showcerts` |

---

## 1. Bootstrap Elasticsearch (chạy 1 lần duy nhất)

### 1.1. Tạo ES user cho Filebeat

Trên bất kỳ node nào có thể gọi ES admin API:

```bash
# Tạo role ghi vào data streams logs-* + đọc monitoring
curl -u elastic:$ES_ADMIN_PASS -X POST "https://es-node-1:9200/_security/role/filebeat_writer" \
  -H 'Content-Type: application/json' -d '{
    "cluster": ["monitor", "read_ilm", "manage_index_templates", "manage_ingest_pipelines"],
    "indices": [
      { "names": ["logs-airflow-*", "logs-spark-*", "logs-hdfs-*", "logs-parse-failures"],
        "privileges": ["create_doc", "create_index", "auto_configure", "view_index_metadata"] }
    ]
  }'

# Tạo user
curl -u elastic:$ES_ADMIN_PASS -X POST "https://es-node-1:9200/_security/user/filebeat_ingest" \
  -H 'Content-Type: application/json' -d '{
    "password": "<GENERATE_STRONG_PASSWORD>",
    "roles": ["filebeat_writer", "monitoring_user"],
    "full_name": "Filebeat ingest user (ai-observability)"
  }'
```

Lưu password vào password manager (ví dụ Vault path `secret/ai-observability/filebeat_ingest`).

### 1.2. PUT ILM, templates, pipelines

```bash
cd /opt/ai-observability
export ES_URL=https://es-node-1:9200
export ES_USER=elastic
export ES_PASS=$ES_ADMIN_PASS
./deploy/bootstrap-es.sh
```

Expected output: 11 dòng `[bootstrap] PUT …` → kết thúc `Done. Verify:`.

### 1.3. Verify bootstrap thành công

```bash
# ILM policy
curl -sS -u $ES_USER:$ES_PASS $ES_URL/_ilm/policy/logs-30d | jq .

# Index templates
curl -sS -u $ES_USER:$ES_PASS $ES_URL/_index_template/logs-airflow | jq '.index_templates[0].index_template.composed_of'
# kỳ vọng: ["logs-observability-common", "logs-airflow-fields"]

# Ingest pipeline simulate (sanity check grok)
curl -sS -u $ES_USER:$ES_PASS -X POST $ES_URL/_ingest/pipeline/logs-airflow-parse/_simulate \
  -H 'Content-Type: application/json' -d '{
    "docs": [{ "_source": { "message": "[2026-04-21T03:15:07.123+0000] {taskinstance.py} ERROR - Task failed" } }]
  }' | jq '.docs[0].doc._source | {"@timestamp", "log.level", "log.logger", message}'
```

Nếu `@timestamp` và `log.level=ERROR` xuất hiện → pipeline OK.

---

## 2. Cài đặt Filebeat trên từng node

### 2.1. Xác định role của node

| Role value (`NODE_ROLE`) | Deploy lên node nào | Log paths sẽ được đọc |
|---|---|---|
| `airflow` | Airflow worker (CeleryExecutor) hoặc scheduler chạy task local | `$AIRFLOW_HOME/logs/dag_id=*/…/attempt=*.log` |
| `spark` | Spark driver host + YARN NodeManager (executor containers) | `$SPARK_LOG_DIR/spark-*.out`, `/var/log/hadoop-yarn/containers/application_*/container_*/std{err,out}` |
| `hdfs` | NameNode + DataNode | `$HADOOP_LOG_DIR/hadoop-*-{namenode,datanode}-*.log` |

> Một node có thể cùng lúc làm cả Spark executor (YARN NodeManager) VÀ HDFS DataNode. Trường hợp này deploy `NODE_ROLE=spark` rồi thêm thủ công `filebeat/inputs.d/hdfs.yml` vào `/etc/filebeat/inputs.d/` — xem §5.

### 2.2. Copy repo code lên node

```bash
# Trên máy admin
rsync -avz /opt/ai-observability/ user@<target-node>:/tmp/ai-observability/
```

Hoặc `git clone` trực tiếp trên target node nếu có quyền.

### 2.3. Chạy installer

SSH lên target node rồi chạy:

```bash
cd /tmp/ai-observability

# Lấy password từ vault (hoặc paste trực tiếp, không commit)
export ES_PASSWORD=$(vault kv get -field=password secret/ai-observability/filebeat_ingest)

# Bắt buộc
export NODE_ROLE=airflow                                    # hoặc spark / hdfs
export ES_HOSTS='["https://es-node-1:9200","https://es-node-2:9200","https://es-node-3:9200"]'
export ES_USERNAME=filebeat_ingest

# Optional labels (default prod + kv-dwh-prod)
export LABELS_ENV=prod
export LABELS_CLUSTER=kv-dwh-prod

sudo -E ./deploy/install-filebeat.sh
```

Script sẽ:
1. Install package Filebeat 8.13.4 (apt/yum) nếu chưa có
2. Copy `filebeat/common.yml` → `/etc/filebeat/filebeat.yml`
3. Copy input tương ứng role → `/etc/filebeat/inputs.d/<role>.yml` (xoá inputs cũ)
4. Ghi `/etc/default/filebeat` với env vars (mode 0600)
5. Drop-in systemd để load EnvironmentFile
6. `filebeat test config` + `filebeat test output` (fail-fast nếu không kết nối được ES)
7. `systemctl enable --now filebeat`

### 2.4. Verify trên node

```bash
# Service up
systemctl status filebeat --no-pager | head -20

# Kiểm tra log không có ERROR sau khởi động
sudo journalctl -u filebeat -n 50 --no-pager | grep -E 'ERROR|WARN' || echo "No errors"

# Filebeat thấy file nào (harvester)
sudo filebeat -c /etc/filebeat/filebeat.yml inputs list 2>/dev/null \
  || sudo grep -E 'Harvester started|input started' /var/log/filebeat/filebeat
```

### 2.5. Verify end-to-end trên ES

Trên máy admin, sau ~30 giây kể từ lúc Filebeat start:

```bash
# Document mới nhất từ node vừa cài (thay <hostname>)
curl -sS -u $ES_USER:$ES_PASS "$ES_URL/logs-airflow-worker/_search?size=1&pretty" -H 'Content-Type: application/json' -d '{
  "query": { "term": { "host.name": "<hostname>" } },
  "sort":  [ { "@timestamp": "desc" } ]
}' | jq '.hits.hits[0]._source | {"@timestamp", service, host: .host.name, "log.level", airflow, message}'
```

Kỳ vọng: có 1 doc với `@timestamp` trong 5 phút gần nhất, `service.type=airflow`, `airflow.dag_id` được điền (nếu node đang chạy task thật).

---

## 3. Rollout strategy

| Phase | Scope | Tiêu chí chuyển phase |
|---|---|---|
| **Pilot** | 1 airflow worker + 1 spark host + 1 hdfs datanode | 48h benchmark pass (p95 < 30s, p99 < 60s, parse fail < 1%) |
| **Canary** | Thêm 20% fleet mỗi service | 24h không có alert mới; ES heap tăng < 10% |
| **Full** | Còn lại | — |

Dùng Ansible inventory hoặc `pssh -h hosts.txt`:

```bash
# hosts-airflow.txt: danh sách hostname worker
pssh -h hosts-airflow.txt -i -x "-o StrictHostKeyChecking=no" \
  "cd /tmp/ai-observability && NODE_ROLE=airflow ES_HOSTS='[\"https://es-node-1:9200\"]' \
   ES_PASSWORD='$ES_PASSWORD' sudo -E ./deploy/install-filebeat.sh"
```

---

## 4. Troubleshooting

### 4.1. `filebeat test output` fail với `x509: certificate signed by unknown authority`
- ES đang dùng CA nội bộ chưa được trust.
- Fix: thêm CA cert vào `/etc/pki/ca-trust/source/anchors/` rồi `update-ca-trust extract` (RHEL) hoặc `/usr/local/share/ca-certificates/` + `update-ca-certificates` (Debian). Hoặc set `ssl.certificate_authorities` trong `common.yml`.

### 4.2. Không thấy doc nào trên ES sau 5 phút
- Check 1: `sudo tail -50 /var/log/filebeat/filebeat` — có lỗi `permission denied` đọc log? → Filebeat chạy với user `root` mặc định, nhưng nếu log set mode `0600` thì cần thêm Filebeat vào group của service (ví dụ `usermod -a -G airflow root` — không khuyến nghị, thay vào đó chmod 0644 cho log dir).
- Check 2: `sudo filebeat -c /etc/filebeat/filebeat.yml -e --once -d "*" 2>&1 | head -100` — chạy foreground để thấy trace input matching.
- Check 3: ES `GET _cat/indices/logs-*?v` có data stream chưa? Nếu `0 docs` kéo dài → vào `logs-parse-failures` check lỗi parse.

### 4.3. Parse failures cao (>1%)
```bash
curl -sS -u $ES_USER:$ES_PASS "$ES_URL/logs-parse-failures/_search?size=5&pretty" \
  -H 'Content-Type: application/json' -d '{
    "sort":[{"@timestamp":"desc"}], "_source":["error.message","message","service.type"]
  }'
```
- Nhìn `error.message` + `message` để biết format log không khớp grok.
- Sửa pattern trong `elasticsearch/ingest-pipelines/logs-<svc>-parse.json` → chạy lại `bootstrap-es.sh` (chỉ overwrite pipeline, không đụng data).
- Không cần restart Filebeat — doc mới sẽ dùng pipeline mới ngay.

### 4.4. Stacktrace bị tách thành nhiều docs
- Multiline pattern không match dòng đầu. Kiểm tra bằng `filebeat -e -d "processors"` để xem raw line.
- Điều chỉnh `pattern` trong `inputs.d/<role>.yml` rồi `systemctl restart filebeat`.

### 4.5. Filebeat CPU cao / queue đầy
- `GET /_cat/thread_pool/write?v` trên ES — nếu `queue > 100` → ES bottleneck, không phải Filebeat.
- Tăng `bulk_max_size` trong `common.yml` từ `1600` → `3200` nếu ES OK nhưng Filebeat chậm.
- Disk queue đầy (`/var/lib/filebeat/diskqueue`): `max_size: 1GB` trong `common.yml`, nâng lên `5GB` nếu ES hay down.

### 4.6. Timestamp trong ES lệch múi giờ
- Ingest pipeline `logs-spark-parse` và `logs-hdfs-parse` dùng `timezone: Asia/Ho_Chi_Minh` cho log4j timestamp không có TZ.
- Nếu cluster chạy UTC: sửa thành `timezone: UTC` và chạy lại `bootstrap-es.sh`.

---

## 5. Ops tasks thường gặp

### 5.1. Rotate password `filebeat_ingest`
```bash
# Tạo password mới
curl -u elastic:$ES_ADMIN_PASS -X POST "$ES_URL/_security/user/filebeat_ingest/_password" \
  -H 'Content-Type: application/json' -d '{"password": "<NEW_PASS>"}'

# Trên mỗi node, update /etc/default/filebeat + restart
sudo sed -i "s|^ES_PASSWORD=.*|ES_PASSWORD='<NEW_PASS>'|" /etc/default/filebeat
sudo systemctl restart filebeat
```

Trong Filebeat restart (5–10s) có queue disk nên không mất log.

### 5.2. Thêm node mới cùng role
Chạy §2.3 trên node mới. Không cần bootstrap lại ES (đã có sẵn templates).

### 5.3. Thêm role thứ 2 cho cùng 1 node (ví dụ node là Spark executor + HDFS DataNode)
```bash
# Sau khi NODE_ROLE=spark đã được install
sudo install -m 0640 /tmp/ai-observability/filebeat/inputs.d/hdfs.yml /etc/filebeat/inputs.d/hdfs.yml
sudo systemctl restart filebeat
# Verify: journalctl -u filebeat | grep -E 'hdfs-(namenode|datanode)-logs.*started'
```

### 5.4. Update ingest pipeline sau khi sửa grok
```bash
# Trên máy admin
cd /opt/ai-observability
# Sửa file elasticsearch/ingest-pipelines/logs-<svc>-parse.json
./deploy/bootstrap-es.sh   # idempotent, chỉ overwrite object đã sửa
```

Doc mới áp pipeline mới ngay. Doc cũ không reindex — nếu cần fix data cũ, dùng `_reindex` tay.

### 5.5. Update Filebeat config trên toàn fleet
```bash
# Sửa filebeat/common.yml hoặc filebeat/inputs.d/<role>.yml
# Rsync + restart qua pssh
pssh -h hosts-airflow.txt -i "sudo rsync -az user@admin:/opt/ai-observability/filebeat/ /tmp/fb-new/ && \
  sudo install -m 0640 /tmp/fb-new/common.yml /etc/filebeat/filebeat.yml && \
  sudo install -m 0640 /tmp/fb-new/inputs.d/airflow.yml /etc/filebeat/inputs.d/airflow.yml && \
  sudo systemctl restart filebeat"
```

### 5.6. Gỡ Filebeat khỏi 1 node (rollback)
```bash
sudo systemctl stop filebeat
sudo systemctl disable filebeat
sudo apt-get remove filebeat   # hoặc yum remove filebeat
sudo rm -rf /etc/filebeat /etc/default/filebeat /var/lib/filebeat /var/log/filebeat
```

Log trên node không bị ảnh hưởng. Data trong ES vẫn giữ đến khi ILM xoá sau 30d.

---

## 6. Checklist go/no-go sau pilot (48h)

- [ ] Tất cả 3 probe latency CSV có > 95% mẫu với `latency_ms < 30000`
- [ ] p99 latency < 60000 ms cho cả 3 service
- [ ] `GET logs-parse-failures/_count` < 1% tổng doc ingested (xem `cluster-stats-end.json` → `indices.docs.count`)
- [ ] ES heap usage delta (begin → end) < 15%
- [ ] Kibana Discover query `service.type:airflow AND log.level:ERROR` hiển thị đúng stacktrace gom 1 doc
- [ ] ILM `POST .ds-logs-airflow-*/_ilm/explain` báo `phase: hot`, chưa rollover (bình thường ở volume <10GB/day, sẽ rollover sau 7d theo `max_age`)
- [ ] Không có alert mới từ Filebeat monitoring trong Kibana Stack Monitoring

Nếu tất cả tick → tiến hành canary rollout §3.

---

## Tham chiếu

- Schema document: [`schema/log-schema.md`](../schema/log-schema.md)
- Bootstrap script: [`deploy/bootstrap-es.sh`](./bootstrap-es.sh)
- Install script: [`deploy/install-filebeat.sh`](./install-filebeat.sh)
- Benchmark: [`benchmark/run-pilot.sh`](../benchmark/run-pilot.sh)
- Plan gốc: `~/.claude/plans/log-c-a-c-c-service-declarative-cloud.md`
