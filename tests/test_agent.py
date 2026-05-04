"""Test agent loop end-to-end với LLM mock.

Verify:
  - LLM tool-calls được dispatch đúng vào toolbox
  - Final RCAReport được augment với task meta + usage
  - Storage.write_report + emit_result_event được gọi đúng thứ tự
"""

from datetime import datetime, timezone
from unittest.mock import MagicMock

from rca.agent import RCAAgent
from rca.schema import RCAReport, RCATask, RootCauseCategory, Severity


def _task():
    return RCATask(
        task_id_correlation="rca-test-1",
        occurred_at=datetime(2026, 4, 21, 3, 15, tzinfo=timezone.utc),
        dag_id="etl_x", task_id="load_y", run_id="run-z",
        try_number=2, hostname="h1",
        operator="PythonOperator",
        exception_class="ValueError", exception_message="bad",
    )


def _stub_report():
    return RCAReport(
        rca_id="placeholder", dag_id="placeholder", task_id="placeholder",
        run_id="placeholder", try_number=0,
        occurred_at=datetime.now(tz=timezone.utc),
        summary="Heap OOM caused by big join",
        root_cause_category=RootCauseCategory.RESOURCE_EXHAUSTION,
        severity=Severity.HIGH, confidence=0.85, is_transient=False,
    )


class _StubLLM:
    def __init__(self, report):
        self.report = report

    def run(self, system, user, toolbox):  # noqa: ARG002
        # Trigger 1 tool call để verify dispatch
        toolbox.call("search_logs", {"service_type": "airflow", "query": "log.level:ERROR"})
        from rca.llm_client import LLMUsage
        usage = LLMUsage()
        usage.prompt_tokens = 1234
        usage.completion_tokens = 567
        usage.tool_call_count = 1
        return self.report, usage, 4321


def test_agent_handle_full_pipeline():
    es = MagicMock()
    es.search.return_value = {
        "hits": {"total": {"value": 0}, "hits": []},
        "aggregations": {"by_run": {"buckets": []}},
    }
    storage = MagicMock()
    storage.write_report.return_value = "es-doc-123"
    storage.emit_result_event.return_value = "redis-msg-1"

    llm = _StubLLM(_stub_report())
    agent = RCAAgent(es_client=es, llm=llm, storage=storage)

    task = _task()
    report, doc_id = agent.handle(task)

    assert doc_id == "es-doc-123"
    # Augmentation
    assert report.rca_id == task.task_id_correlation
    assert report.dag_id == task.dag_id
    assert report.task_id == task.task_id
    assert report.run_id == task.run_id
    assert report.try_number == task.try_number
    assert report.tool_call_count == 1
    assert report.prompt_tokens == 1234
    assert report.completion_tokens == 567
    assert report.latency_ms == 4321
    assert report.generated_at is not None

    # Storage được gọi đúng thứ tự: write trước, emit sau
    assert storage.method_calls[0][0] == "write_report"
    assert storage.method_calls[1][0] == "emit_result_event"
    storage.emit_result_event.assert_called_once_with(report, "es-doc-123")


def test_agent_initial_context_failure_does_not_crash():
    """Pre-fetch ES log có thể fail (vd index chưa ready) — agent vẫn tiếp tục."""
    es = MagicMock()
    es.search.side_effect = RuntimeError("ES boot")
    storage = MagicMock()
    storage.write_report.return_value = "id"
    storage.emit_result_event.return_value = "x"

    # LLM stub không gọi tool nữa (vì search.side_effect sẽ làm tool fail nhưng không raise)
    llm = MagicMock()
    from rca.llm_client import LLMUsage
    llm.run.return_value = (_stub_report(), LLMUsage(), 100)

    agent = RCAAgent(es_client=es, llm=llm, storage=storage)
    report, _ = agent.handle(_task())
    assert report.summary == "Heap OOM caused by big join"
