"""Airflow cluster-wide failure hook.

Drop file này vào `$AIRFLOW_HOME/config/airflow_local_settings.py` (Airflow 2.7+).
Mọi DAG sẽ tự động trigger RCA mà không cần sửa code DAG.

Yêu cầu node Airflow đã cài: `pip install ai-observability[airflow]`
(chỉ kéo redis + structlog, không kéo openai/elasticsearch).

Env vars phải set trên Airflow worker/scheduler:
  RCA_REDIS_URL=redis://redis-1.kv-dwh-prod:6379/0
  RCA_REDIS_STREAM_TASKS=rca:tasks
  RCA_CLUSTER_LABEL=kv-dwh-prod
  RCA_ENV_LABEL=prod
"""

from rca.callbacks import airflow_on_failure_callback


def task_failure_alert(context):  # noqa: D401
    """Hook Airflow gọi mặc định khi task fail."""
    airflow_on_failure_callback(context)
