Story 1 — Log Ingestion Pipeline

Task: Thiết kế log schema thống nhất (Airflow/Spark/HDFS)
Task: Triển khai Filebeat/Fluentd collector trên các node
Task: Cấu hình Elasticsearch index templates + ILM policy
Task: Test & benchmark throughput pipeline


Story 2 — AI Agent Root Cause Analysis

Task: Xây dựng failure detector hook vào Airflow callbacks
Task: Thiết kế prompt engineering cho RCA agent
Task: Tích hợp LLM API (Claude/OpenAI) vào RCA workflow
Task: Validate độ chính xác phân tích root cause


Story 3 — Proactive Alert → Slack + Jira auto-ticket

Task: Cấu hình alerting rules trong Elasticsearch/Kibana
Task: Tích hợp Slack webhook cho kênh #data-alerts
Task: Tự động tạo Jira ticket khi job failure qua Jira API
Task: Định nghĩa alert severity levels và routing rules


Story 4 — Kibana Dashboard Pipeline Health

Task: Thiết kế layout dashboard (DAG status, SLA, error rate)
Task: Xây dựng các Kibana visualizations & saved searches
Task: Cấu hình auto-refresh và time range defaults
Task: Viết tài liệu hướng dẫn sử dụng dashboard
