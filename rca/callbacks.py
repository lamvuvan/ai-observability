"""Airflow `on_failure_callback` — push RCATask vào Redis stream.

Nguyên tắc:
  - **Không gọi LLM ở đây**. Callback chạy trong worker process Airflow, phải
    nhanh (<1s) và không bao giờ raise (sẽ làm Airflow log đè lên failure gốc).
  - Mọi exception trong callback đều được nuốt + log. Worker RCA tự pick task
    sau, nếu Redis down thì RCA miss event này thôi.
  - Module này chỉ phụ thuộc `redis` + `pydantic` (extras `airflow`), KHÔNG import
    `openai` / `elasticsearch` để cài lên Airflow node được nhẹ.

Sử dụng trong DAG:

    from rca.callbacks import airflow_on_failure_callback

    default_args = {
        "on_failure_callback": airflow_on_failure_callback,
        ...
    }

Hoặc gắn cluster-wide bằng airflow_local_settings.py:

    # $AIRFLOW_HOME/config/airflow_local_settings.py
    from rca.callbacks import airflow_on_failure_callback as task_failure_alert
"""

from __future__ import annotations

import logging
import os
import socket
import traceback
import uuid
from datetime import datetime, timezone
from typing import Any

from rca.queue import producer
from rca.schema import RCATask

logger = logging.getLogger("rca.callbacks")

_TRACEBACK_MAX_BYTES = 8 * 1024  # 8KB


def _safe_str(v: Any, limit: int = 1000) -> str | None:
    if v is None:
        return None
    s = str(v)
    if len(s) > limit:
        return s[:limit] + f"...(truncated {len(s) - limit} bytes)"
    return s


def _capture_traceback(exception: BaseException | None) -> str | None:
    if exception is None:
        return None
    tb = "".join(traceback.format_exception(type(exception), exception, exception.__traceback__))
    if len(tb.encode("utf-8")) > _TRACEBACK_MAX_BYTES:
        encoded = tb.encode("utf-8")[-_TRACEBACK_MAX_BYTES:]
        tb = encoded.decode("utf-8", errors="ignore")
        tb = "...(truncated)\n" + tb
    return tb


def _resolve_redis_config() -> tuple[str, str]:
    """Đọc Redis config từ env vì callback không qua pydantic-settings (lazy import).

    Tránh import `rca.config` ở đây — `rca.config` yêu cầu OPENAI_API_KEY / ES_PASSWORD
    không cần thiết trên Airflow node.
    """
    url = os.environ.get("RCA_REDIS_URL", "redis://redis-1.kv-dwh-prod:6379/0")
    stream = os.environ.get("RCA_REDIS_STREAM_TASKS", "rca:tasks")
    return url, stream


def airflow_on_failure_callback(context: dict[str, Any]) -> None:
    """`on_failure_callback` Airflow gọi với `context` chuẩn.

    `context` keys (Airflow ≥ 2.7):
      task_instance, dag, ti, task, exception, run_id, dag_run, …
    """
    try:
        ti = context.get("task_instance") or context.get("ti")
        dag_run = context.get("dag_run")
        task = context.get("task")
        exc = context.get("exception")

        if ti is None:
            logger.warning("[rca-callback] No task_instance in context, skip")
            return

        task_obj = task if task is not None else getattr(ti, "task", None)
        operator_name = task_obj.__class__.__name__ if task_obj is not None else None

        execution_date = None
        for attr in ("logical_date", "execution_date"):
            if hasattr(ti, attr):
                v = getattr(ti, attr)
                if isinstance(v, datetime):
                    execution_date = v.astimezone(timezone.utc) if v.tzinfo else v.replace(tzinfo=timezone.utc)
                    break

        run_id = getattr(ti, "run_id", None) or (getattr(dag_run, "run_id", None) if dag_run else None)
        if not run_id:
            logger.warning("[rca-callback] Could not resolve run_id, skip")
            return

        rca_task = RCATask(
            task_id_correlation=str(uuid.uuid4()),
            occurred_at=datetime.now(tz=timezone.utc),
            dag_id=ti.dag_id,
            task_id=ti.task_id,
            run_id=run_id,
            try_number=int(getattr(ti, "try_number", 1)),
            map_index=int(getattr(ti, "map_index", -1)),
            execution_date=execution_date,
            operator=operator_name,
            exception_class=type(exc).__name__ if exc else None,
            exception_message=_safe_str(exc, limit=2000),
            exception_traceback=_capture_traceback(exc) if isinstance(exc, BaseException) else None,
            hostname=socket.gethostname(),
            log_url=getattr(ti, "log_url", None),
            cluster=os.environ.get("RCA_CLUSTER_LABEL", "kv-dwh-prod"),
            env=os.environ.get("RCA_ENV_LABEL", "prod"),
        )

        url, stream = _resolve_redis_config()
        with producer(url, stream) as q:
            msg_id = q.push(rca_task)
        logger.info(
            "[rca-callback] enqueued rca_id=%s dag=%s task=%s run=%s msg_id=%s",
            rca_task.task_id_correlation, rca_task.dag_id, rca_task.task_id, rca_task.run_id, msg_id,
        )
    except Exception as e:  # noqa: BLE001
        # NEVER raise — would override the original task failure in Airflow log.
        logger.exception("[rca-callback] swallowed error to protect task failure log: %s", e)
