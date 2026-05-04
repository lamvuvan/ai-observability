"""Orchestrator — biến 1 RCATask thành 1 RCAReport hoàn chỉnh đã ghi xuống ES.

Lifecycle:
    fetch initial log context (Airflow task log) → render user prompt
    → llm.run(system, user, toolbox) → augment report meta → storage.write_report
    → storage.emit_result_event → return doc_id

Tách khỏi worker để dễ test: chỉ cần inject 4 component (es_client, llm, toolbox factory,
storage) là chạy được unit-level.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from elasticsearch import Elasticsearch

from rca.config import settings
from rca.llm_client import RCALLMClient
from rca.prompts import render_user_prompt, system_prompt
from rca.schema import RCAReport, RCATask
from rca.storage import RCAStorage
from rca.tools import RCAToolbox, SearchLogsArgs

logger = logging.getLogger(__name__)


class RCAAgent:
    def __init__(
        self,
        es_client: Elasticsearch,
        llm: RCALLMClient,
        storage: RCAStorage,
        toolbox_factory: Callable[[Elasticsearch, RCATask], RCAToolbox] | None = None,
    ) -> None:
        self.es = es_client
        self.llm = llm
        self.storage = storage
        self.toolbox_factory = toolbox_factory or RCAToolbox

    def handle(self, task: RCATask) -> tuple[RCAReport, str]:
        """Chạy full RCA pipeline cho 1 task. Trả về (report, es_doc_id)."""
        logger.info(
            "Handling RCA rca_id=%s dag=%s task=%s try=%d",
            task.task_id_correlation, task.dag_id, task.task_id, task.try_number,
        )

        toolbox = self.toolbox_factory(self.es, task)

        # 1. Pre-fetch initial log context (cuối-cuối N dòng quanh failure)
        recent = self._fetch_initial_context(toolbox, task)

        # 2. Render prompts
        sys_prompt = system_prompt()
        user_prompt = render_user_prompt(task, recent)

        # 3. LLM tool-use loop → final structured RCAReport
        report, usage, latency_ms = self.llm.run(sys_prompt, user_prompt, toolbox)

        # 4. Augment meta (LLM không tự fill các trường này)
        report.rca_id = task.task_id_correlation  # đảm bảo đúng correlation
        report.dag_id = task.dag_id
        report.task_id = task.task_id
        report.run_id = task.run_id
        report.try_number = task.try_number
        report.occurred_at = task.occurred_at
        report.cluster = task.cluster
        report.env = task.env
        report.generated_at = datetime.now(tz=timezone.utc)
        report.model = settings.openai_model
        report.tool_call_count = usage.tool_call_count
        report.prompt_tokens = usage.prompt_tokens
        report.completion_tokens = usage.completion_tokens
        report.latency_ms = latency_ms

        # 5. Persist + emit
        doc_id = self.storage.write_report(report)
        self.storage.emit_result_event(report, doc_id)

        logger.info(
            "Completed RCA rca_id=%s category=%s severity=%s confidence=%.2f tools=%d latency=%dms",
            report.rca_id, report.root_cause_category, report.severity,
            report.confidence, usage.tool_call_count, latency_ms,
        )
        return report, doc_id

    # ---- internals --------------------------------------------------------

    def _fetch_initial_context(self, toolbox: RCAToolbox, task: RCATask) -> list[dict]:
        """Pre-fetch N dòng task log gần thời điểm fail.

        Lý do làm trước thay vì để LLM gọi tool: tiết kiệm 1 tool turn cho case 90%
        (LLM luôn cần đọc log task fail). LLM vẫn có thể gọi `search_logs` nếu cần
        zoom rộng hơn.
        """
        try:
            args = SearchLogsArgs(
                service_type="airflow",
                query=(
                    f'airflow.dag_id:"{task.dag_id}" AND '
                    f'airflow.task_id:"{task.task_id}" AND '
                    f'airflow.run_id:"{task.run_id}"'
                ),
                from_time=task.occurred_at - timedelta(minutes=15),
                to_time=task.occurred_at + timedelta(minutes=2),
                size=settings.log_lines_initial,
                sort_desc=False,  # chronological để LLM dễ đọc flow
            )
            result = toolbox.search_logs(args)
            return result.get("hits", [])
        except Exception as e:  # noqa: BLE001
            logger.warning("Initial log context fetch failed: %s", e)
            return []
