"""ES + Redis sinks cho RCA report.

- `RCAStorage.write_report` ghi RCAReport vào data stream `rca-reports` → trả về ES doc_id.
- `RCAStorage.emit_result_event` push RCAResultEvent vào Redis stream `rca:results`
  (cho Story 3 alerting consume).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from elasticsearch import Elasticsearch

from rca.config import settings
from rca.queue import RedisStreamQueue
from rca.schema import RCAReport, RCAResultEvent

logger = logging.getLogger(__name__)


class RCAStorage:
    def __init__(self, es: Elasticsearch, results_queue: RedisStreamQueue) -> None:
        self.es = es
        self.results_queue = results_queue

    def write_report(self, report: RCAReport) -> str:
        """Index report vào data stream `rca-reports`. Trả về _id."""
        if report.generated_at is None:
            report.generated_at = datetime.now(tz=timezone.utc)
        doc = report.model_dump(mode="json")
        # Data stream cần `@timestamp` ở top-level
        doc["@timestamp"] = doc["generated_at"]
        # `op_type=create` là yêu cầu của data stream
        resp = self.es.index(
            index=settings.es_rca_reports_index,
            document=doc,
            op_type="create",
        )
        doc_id = resp["_id"]
        logger.info("Wrote RCA report rca_id=%s es_id=%s", report.rca_id, doc_id)
        return doc_id

    def emit_result_event(self, report: RCAReport, es_document_id: str) -> str:
        evt = RCAResultEvent(
            rca_id=report.rca_id,
            dag_id=report.dag_id,
            task_id=report.task_id,
            run_id=report.run_id,
            severity=report.severity,
            root_cause_category=report.root_cause_category,
            confidence=report.confidence,
            summary=report.summary,
            es_document_id=es_document_id,
            generated_at=report.generated_at or datetime.now(tz=timezone.utc),
        )
        msg_id = self.results_queue.push(evt)
        logger.info("Emitted result event rca_id=%s redis_msg=%s", report.rca_id, msg_id)
        return msg_id
