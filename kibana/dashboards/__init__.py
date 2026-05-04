"""Builder cho Kibana saved objects (Story 4 dashboard).

Module này pure-function, không import từ rca/alerter — chạy độc lập:

    python -m kibana.dashboards.build > kibana/saved-objects/pipeline-health.ndjson

Output là 1 NDJSON với:
  - 4 data view (logs-airflow-*, logs-spark-*, logs-hdfs-*, rca-reports*)
  - 1 saved search (recent failures table)
  - ~9 Lens visualization
  - 1 dashboard "Pipeline Health Overview" combine tất cả

ID là md5(name) — deterministic, re-import = update không tạo duplicate.
"""
