"""Verify callback robust:
  - Push được message hợp lệ vào Redis stream khi context đủ.
  - Không raise khi context thiếu / Redis down (callback phải nuốt mọi lỗi).
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from rca.callbacks import airflow_on_failure_callback


def _make_ti(**overrides):
    base = dict(
        dag_id="d1", task_id="t1", run_id="run-1",
        try_number=2, map_index=-1,
        log_url="http://airflow/log",
        logical_date=datetime(2026, 4, 21, 3, 0, tzinfo=timezone.utc),
        task=SimpleNamespace(__class__=SimpleNamespace(__name__="PythonOperator")),
    )
    base.update(overrides)
    ti = SimpleNamespace(**base)
    return ti


@patch("rca.callbacks.producer")
def test_callback_pushes_payload(mock_producer):
    mock_q = MagicMock()
    mock_q.push.return_value = "1234567890-0"
    mock_producer.return_value.__enter__.return_value = mock_q

    ctx = {
        "task_instance": _make_ti(),
        "exception": ValueError("boom"),
    }
    airflow_on_failure_callback(ctx)

    mock_q.push.assert_called_once()
    rca_task = mock_q.push.call_args[0][0]
    assert rca_task.dag_id == "d1"
    assert rca_task.task_id == "t1"
    assert rca_task.run_id == "run-1"
    assert rca_task.try_number == 2
    assert rca_task.exception_class == "ValueError"
    assert "boom" in (rca_task.exception_message or "")
    # traceback.format_exception trả về ít nhất "ValueError: boom" cho cả exception chưa raise
    assert rca_task.exception_traceback is not None
    assert "ValueError" in rca_task.exception_traceback


@patch("rca.callbacks.producer", side_effect=RuntimeError("redis down"))
def test_callback_swallows_redis_error(_mock):
    ctx = {"task_instance": _make_ti(), "exception": ValueError("x")}
    # Must not raise
    airflow_on_failure_callback(ctx)


def test_callback_handles_missing_ti():
    # No task_instance, no ti — nuốt + early return
    airflow_on_failure_callback({})
    airflow_on_failure_callback({"task_instance": None})


@patch("rca.callbacks.producer")
def test_traceback_truncation(mock_producer):
    mock_q = MagicMock()
    mock_producer.return_value.__enter__.return_value = mock_q

    # Create exception WITH traceback
    try:
        raise RuntimeError("synthetic " + "y" * 20_000)
    except RuntimeError as e:
        exc = e

    ctx = {"task_instance": _make_ti(), "exception": exc}
    airflow_on_failure_callback(ctx)
    rca_task = mock_q.push.call_args[0][0]
    # Hard cap 8KB + "...(truncated)" prefix
    assert rca_task.exception_traceback is not None
    assert len(rca_task.exception_traceback.encode("utf-8")) <= 8 * 1024 + 64
