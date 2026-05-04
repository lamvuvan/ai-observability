# Pipeline Health Dashboard — User Guide (Story 4)

**Đối tượng**: data engineer, on-call, SRE đang giám sát pipeline Airflow/Spark/HDFS.
**Tiền đề**: Story 1 (log → ES) + Story 2 (RCA report) đã chạy. Story 3 không bắt buộc nhưng có thì nhiều ngữ cảnh hơn.

---

## 0. Cài đặt (1 lần)

```bash
KIBANA_URL=https://kibana.kv-dwh-prod \
KIBANA_USER=elastic \
KIBANA_PASS=$KIBANA_ADMIN_PASS \
./kibana/import-saved-objects.sh
```

Script sẽ:
1. Re-build NDJSON từ source code (`python -m kibana.dashboards.build`)
2. POST `?overwrite=true` vào `/api/saved_objects/_import`
3. In summary số saved object đã import

Mở dashboard: **Kibana → Dashboards → "Pipeline Health Overview"** (tag `ai-observability`).

Cập nhật sau này (vd thêm panel): edit `kibana/dashboards/build.py` → chạy lại script. ID deterministic nên overwrite không tạo bản sao.

---

## 1. Tổng quan layout

```
┌─────────────────────────────────────────────────────────────────────┐
│ Row 1 — KPI tiles (24h):  4 cards × 6 cols                         │
│ [Task failures] [DAGs failed] [RCA reports] [Mean RCA latency]     │
├─────────────────────────────────────────────────────────────────────┤
│ Row 2 — DAG status:                                                │
│ [Top failing DAGs       ] [Errors per DAG over time              ] │
│ (datatable, 8 cols)        (stacked bar, 16 cols)                  │
├─────────────────────────────────────────────────────────────────────┤
│ Row 3 — Recent task failures (saved search, full width 24 cols)    │
├─────────────────────────────────────────────────────────────────────┤
│ Row 4 — Error rate trend per service:                              │
│ [Airflow error rate] [Spark error rate] [HDFS error rate]          │
│ (line chart, 8 cols each)                                          │
├─────────────────────────────────────────────────────────────────────┤
│ Row 5 — Top error hosts (datatable, 12 cols)                       │
└─────────────────────────────────────────────────────────────────────┘
```

**Time range mặc định**: `now-24h → now`.
**Auto-refresh**: 30 giây.
Cả 2 đều save trong dashboard — đổi local sẽ không persist trừ khi user có quyền save.

---

## 2. Đọc từng panel

### 2.1 KPI tile row

| Tile | Đo gì | Khi nào báo động |
|---|---|---|
| **Task failures (24h)** | Số dòng `log.level:(ERROR OR FATAL) AND airflow.task_id:*` | Bất thường nếu vọt > P95 lịch sử (so qua time range 7d) |
| **DAGs with failures (24h)** | Distinct count `airflow.dag_id` của ERROR | Nếu = 0 mà tile bên cạnh > 0 → schema lỗi (parse fail). Nếu nhiều DAG cùng fail → outage upstream chung (kafka, source DB) |
| **RCA reports (24h)** | Count document trong `rca-reports*` | Nên xấp xỉ "Task failures (24h)" ÷ try_number trung bình. Lệch xa → RCA worker đang stuck (xem RCA-RUNBOOK §5.2) |
| **Mean RCA latency (ms)** | Avg `latency_ms` trong rca-reports | > 60_000ms cảnh báo OpenAI rate-limit hoặc tool turn ăn quota |

> **Drill-through**: click số → Lens UI cho phép "View in Discover" để xem raw documents.

### 2.2 DAG status section

**Top failing DAGs (24h)** — Datatable.
- Sorted desc theo count of ERROR.
- Click 1 row → Kibana show "Filter on this value" → toàn dashboard auto filter theo DAG đó.
  Xoá filter ở pin trên đầu khi xong.

**Errors per DAG over time** — Stacked bar chart.
- X-axis: thời gian (auto interval).
- Stack: top 10 DAG.
- Pattern điển hình:
  - **Cột đột ngột rất cao** = mass failure tại 1 thời điểm (upstream outage)
  - **1 DAG "tô" liên tục** suốt 24h = DAG đó retry loop, đáng investigate
  - **Cột ngắt quãng cùng giờ mỗi ngày** = scheduled job lặp pattern fail (data quality buổi đó)

**Recent task failures** — Saved search (Discover-style).
- Cột mặc định: timestamp, dag_id, task_id, run_id, level, host, message
- Click row → expand JSON → có thể xem `airflow.try_number`, `airflow.run_id`, full message.
- Click `airflow.dag_id` value → "Filter for value" → focus vào DAG đó.
- Hữu ích để tìm exception message exact, copy paste vào ticket.

### 2.3 Error rate trend section (3 line charts)

**Airflow / Spark / HDFS error rate** — Line chart count of ERROR/FATAL.

Đọc song song 3 chart để tách biệt nguồn gốc:
- **Airflow tăng + Spark/HDFS phẳng** → vấn đề ở Python operator hoặc scheduler
- **Airflow tăng + Spark tăng** → SparkSubmit failures → check executor, YARN
- **HDFS tăng** → infra-level (replication, disk, NameNode pressure) — cần escalate ngay
- **Cả 3 cùng tăng** → cluster-wide outage (network, ES, ZooKeeper…)

**Top error hosts (24h)** — Datatable.
- Host (`host.name`) sinh nhiều ERROR nhất.
- Nếu 1 host chiếm > 50% errors → host đó có vấn đề (disk full, network), drill xuống bằng filter `host.name:<value>`.

---

## 3. Query patterns hữu ích (gõ vào search bar trên cùng)

| Use case | KQL |
|---|---|
| Chỉ xem 1 DAG | `airflow.dag_id : "etl_sales_daily"` |
| Chỉ xem 1 task type | `airflow.task_id : "load_fact_*"` |
| Loại bỏ DAG test/dev | `not airflow.dag_id : *test* and not airflow.dag_id : *dev*` |
| Spark OOM | `service.type : "spark" and message : "OutOfMemoryError"` |
| HDFS replication issue | `service.type : "hdfs" and message : "Replication"` |
| RCA cần human review (low confidence) | `confidence < 0.5` (data view rca-reports*) |
| RCA bị classify "unknown" | `root_cause_category : "unknown"` (data view rca-reports*) |

---

## 4. Drill xuống RCA report

Dashboard này **không có** section RCA dành riêng (theo spec). Để xem RCA detail của 1 task fail:

1. Trong panel "Recent task failures", copy `airflow.dag_id` + `airflow.run_id`.
2. **Discover → data view `rca-reports*`** → search KQL:
   ```
   dag_id : "<dag_id>" and run_id : "<run_id>"
   ```
3. Mở doc → xem full `summary`, `evidence[]`, `suggested_actions[]`, `root_cause_category`, `confidence`.

> Tip: bookmark URL Discover với query template để jump nhanh.

---

## 5. Mở rộng dashboard

### 5.1 Thêm panel mới
Edit `kibana/dashboards/build.py`:
1. Add helper call vào 1 trong 3 section function (`build_overview_kpis` / `build_dag_status` / `build_error_trend`).
2. Add panel grid coords trong `build_dashboard`. Lưu ý 24-col grid, không overlap.
3. Run `./kibana/import-saved-objects.sh`.

### 5.2 Tạo dashboard mới (vd "RCA Insights")
Tạo file `kibana/dashboards/rca_insights.py` tương tự, đăng ký vào `build.py:build_all`. Output cùng NDJSON nhưng có nhiều dashboard saved object.

### 5.3 Thay đổi default time range
Edit `build.py:build_dashboard()`:
```python
return dashboard(
    ...
    time_from="now-7d",
    time_to="now",
    refresh_interval_ms=300_000,  # 5 phút
)
```

---

## 6. Troubleshooting

| Symptom | Nguyên nhân | Fix |
|---|---|---|
| Panel "no results found" | Index template `logs-airflow-*` chưa có data — Filebeat chưa start, hoặc query KQL sai field name | Check Discover trực tiếp trên data view |
| KPI "RCA reports = 0" | RCA worker chưa gửi report nào, hoặc index name khác | `journalctl -u rca-worker` + `GET rca-reports/_count` |
| Mean RCA latency = N/A | RCA worker chưa fill `latency_ms` (version cũ) | Nâng version, RCA report mới sẽ có |
| "Page wouldn't load — saved object missing" | Import skipped 1 reference. | Re-run import script với `?overwrite=true`, kiểm tra summary success count. |
| Dashboard trống sau import | Time range default đè lên user filter cũ. | Click clock icon trên đầu, set "Last 24 hours" lại. |
| Refresh không tự động | User pause → save dashboard không có quyền persist. | Owner re-save dashboard với refresh = 30s. |

---

## 7. Pass criteria sau cài đặt

- [ ] Dashboard "Pipeline Health Overview" hiển thị trong Kibana → Dashboards
- [ ] 4 KPI tile load số (không lỗi 500)
- [ ] "Top failing DAGs" có ít nhất 1 row (nếu cluster đang chạy thật)
- [ ] "Recent task failures" load row mới nhất < 60s
- [ ] 3 chart "X error rate" hiển thị line (kể cả khi 0 — vẫn vẽ trục)
- [ ] Auto-refresh mỗi 30s — top-right hiển thị "Refresh: 30 seconds"

---

## Tham chiếu

- Source code dashboard: [`kibana/dashboards/build.py`](../kibana/dashboards/build.py)
- Lens helpers: [`kibana/dashboards/lens_helpers.py`](../kibana/dashboards/lens_helpers.py)
- NDJSON output: [`kibana/saved-objects/pipeline-health.ndjson`](../kibana/saved-objects/pipeline-health.ndjson) (auto-generated, commit để diff dễ)
- Story 1 runbook (log ingest): [`deploy/RUNBOOK.md`](../deploy/RUNBOOK.md)
- Story 2 runbook (RCA): [`docs/RCA-RUNBOOK.md`](RCA-RUNBOOK.md)
- Story 3 runbook (alerter): [`docs/ALERTER-RUNBOOK.md`](ALERTER-RUNBOOK.md)
