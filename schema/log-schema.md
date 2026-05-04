# Unified Log Schema — Airflow / Spark / HDFS

Base: **Elastic Common Schema (ECS) v8.x**. Mọi document ingest về data stream `logs-<service>-<node>` đều tuân theo schema này để RCA agent (Story 2), alerting (Story 3) và dashboard (Story 4) query thống nhất.

## Core fields (mọi event)

| Field | Type | Required | Mô tả | Ví dụ |
|---|---|---|---|---|
| `@timestamp` | date (UTC) | yes | Thời điểm event xảy ra (không phải lúc ingest) | `2026-04-21T03:15:07.123Z` |
| `service.type` | keyword | yes | Loại service | `airflow` / `spark` / `hdfs` |
| `service.node` | keyword | yes | Vai trò node trong service | `scheduler` / `worker` / `driver` / `executor` / `namenode` / `datanode` |
| `event.dataset` | keyword | yes | `${service.type}.${service.node}` | `airflow.task`, `spark.executor` |
| `host.name` | keyword | yes | Hostname node sinh log | `dwh-airflow-worker-03` |
| `host.ip` | ip | yes | IP nội bộ | `10.20.30.41` |
| `log.level` | keyword | yes | Log level chuẩn hoá uppercase | `DEBUG` / `INFO` / `WARN` / `ERROR` / `FATAL` |
| `log.logger` | keyword | no | Tên logger Java/Python | `org.apache.spark.SparkContext` |
| `message` | text + `.keyword` | yes | Message đã trim, multiline gom 1 doc | `Task failed: ...` |
| `labels.env` | keyword | yes | Môi trường | `prod` / `staging` |
| `labels.cluster` | keyword | yes | Tên cluster logic | `kv-dwh-prod` |
| `trace.id` | keyword | no | Correlation ID cross-service (reserved cho Story 2) | `dag:etl_sales#run:2026-04-21T00` |

## Namespace `airflow.*`

| Field | Type | Từ đâu ra | Ví dụ |
|---|---|---|---|
| `airflow.dag_id` | keyword | parse path `dag_id=*` | `etl_sales_daily` |
| `airflow.task_id` | keyword | parse path `task_id=*` | `load_fact_orders` |
| `airflow.run_id` | keyword | parse path `run_id=*` | `scheduled__2026-04-21T00:00:00+00:00` |
| `airflow.try_number` | integer | parse path `attempt=*.log` | `2` |
| `airflow.execution_date` | date | derive từ `run_id` nếu scheduled | `2026-04-21T00:00:00Z` |
| `airflow.map_index` | integer | parse path nếu dynamic task | `-1` (non-mapped) hoặc `0..n` |

## Namespace `spark.*`

| Field | Type | Từ đâu ra | Ví dụ |
|---|---|---|---|
| `spark.app_id` | keyword | parse path container `application_*` | `application_1713600000000_0042` |
| `spark.app_name` | keyword | parse từ driver startup log | `etl_sales_daily.load_fact_orders` |
| `spark.container_id` | keyword | parse path `container_*` | `container_1713600000000_0042_01_000007` |
| `spark.executor_id` | keyword | parse log startup message | `1`, `2`, ... hoặc `driver` |
| `spark.job_id` | integer | parse log `Running job N` | `15` |
| `spark.stage_id` | integer | parse log `Submitting stage N` | `23` |
| `spark.task_id` | long | parse log `Starting task N.M in stage` | `1247` |

## Namespace `hdfs.*`

| Field | Type | Từ đâu ra | Ví dụ |
|---|---|---|---|
| `hdfs.component` | keyword | từ filename | `namenode` / `datanode` |
| `hdfs.block_id` | keyword | grok phụ khi message có `blk_*` | `blk_1073741850_1026` |
| `hdfs.operation` | keyword | extract từ message | `BLOCK_RECEIVED` / `REPLICATION` / `DELETE` |

## Ví dụ document

### Airflow task log
```json
{
  "@timestamp": "2026-04-21T03:15:07.123Z",
  "service": { "type": "airflow", "node": "worker" },
  "event": { "dataset": "airflow.task" },
  "host": { "name": "dwh-airflow-worker-03", "ip": "10.20.30.41" },
  "log": { "level": "ERROR", "logger": "airflow.task" },
  "message": "Task failed with exception\nTraceback (most recent call last):\n  ...",
  "labels": { "env": "prod", "cluster": "kv-dwh-prod" },
  "airflow": {
    "dag_id": "etl_sales_daily",
    "task_id": "load_fact_orders",
    "run_id": "scheduled__2026-04-21T00:00:00+00:00",
    "try_number": 2,
    "map_index": -1
  }
}
```

### Spark executor log
```json
{
  "@timestamp": "2026-04-21T03:14:58.005Z",
  "service": { "type": "spark", "node": "executor" },
  "event": { "dataset": "spark.executor" },
  "host": { "name": "dwh-spark-worker-07", "ip": "10.20.30.57" },
  "log": { "level": "WARN", "logger": "org.apache.spark.scheduler.TaskSetManager" },
  "message": "Lost task 12.0 in stage 5.0 (TID 1247): ExecutorLostFailure",
  "labels": { "env": "prod", "cluster": "kv-dwh-prod" },
  "spark": {
    "app_id": "application_1713600000000_0042",
    "container_id": "container_1713600000000_0042_01_000007",
    "executor_id": "5",
    "stage_id": 5,
    "task_id": 1247
  }
}
```

### HDFS DataNode log
```json
{
  "@timestamp": "2026-04-21T03:14:30.900Z",
  "service": { "type": "hdfs", "node": "datanode" },
  "event": { "dataset": "hdfs.datanode" },
  "host": { "name": "dwh-hdfs-dn-02", "ip": "10.20.30.12" },
  "log": { "level": "INFO", "logger": "org.apache.hadoop.hdfs.server.datanode.DataNode" },
  "message": "Received BP-123-10.20.30.10-1700000000000:blk_1073741850_1026 size 134217728 from /10.20.30.11",
  "labels": { "env": "prod", "cluster": "kv-dwh-prod" },
  "hdfs": {
    "component": "datanode",
    "block_id": "blk_1073741850_1026",
    "operation": "BLOCK_RECEIVED"
  }
}
```

## Index strategy

- Data streams per (service, node):
  - `logs-airflow-worker`, `logs-airflow-scheduler` (tương lai)
  - `logs-spark-driver`, `logs-spark-executor`
  - `logs-hdfs-namenode`, `logs-hdfs-datanode`
- Tất cả dùng chung ILM policy `logs-30d`: 7d hot → 23d warm → delete.
- Parse failure landing vào index riêng `logs-parse-failures` để debug grok.
