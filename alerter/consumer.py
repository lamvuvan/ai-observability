"""Redis Streams consumer cho `rca:results` (output từ Story 2 RCA worker).

Dùng `RedisStreamQueue` đã có sẵn ở rca/queue.py — không tạo wrapper mới.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from pydantic import ValidationError

from alerter.config import settings
from alerter.processor import AlertProcessor
from alerter.sources import alert_from_rca
from rca.queue import RedisStreamQueue
from rca.schema import RCAResultEvent

logger = logging.getLogger(__name__)


_RECLAIM_INTERVAL_S = 60


class RCAResultConsumer:
    """Long-running consumer chạy trong thread, đẩy event qua AlertProcessor."""

    def __init__(
        self,
        processor: AlertProcessor,
        kibana_base_url: str | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.processor = processor
        self.kibana_base_url = kibana_base_url
        self.stop_event = stop_event or threading.Event()
        self._queue = RedisStreamQueue(
            redis_url=settings.redis_url,
            stream=settings.redis_stream_results,
            consumer_group=settings.redis_consumer_group,
            consumer_name=settings.redis_consumer_name,
            max_pending_minutes=10,
        )

    def start(self) -> None:
        """Block forever (cho tới khi stop_event set)."""
        self._queue.ensure_group()
        logger.info(
            "rca_consumer_started group=%s name=%s stream=%s",
            settings.redis_consumer_group, settings.redis_consumer_name, settings.redis_stream_results,
        )
        last_reclaim = 0.0
        while not self.stop_event.is_set():
            now = time.time()
            if now - last_reclaim > _RECLAIM_INTERVAL_S:
                self._reclaim_safe()
                last_reclaim = now
            self._consume_safe()
        logger.info("rca_consumer_stopped")

    def start_in_thread(self) -> threading.Thread:
        t = threading.Thread(target=self.start, name="rca-consumer", daemon=True)
        t.start()
        return t

    # ---- internals --------------------------------------------------------

    def _consume_safe(self) -> None:
        try:
            for msg in self._queue.consume(count=1, block_ms=settings.redis_block_ms):
                self._handle(msg.msg_id, msg.payload)
        except Exception:  # noqa: BLE001
            logger.exception("rca_consume_cycle_failed; backoff 5s")
            time.sleep(5)

    def _reclaim_safe(self) -> None:
        try:
            for msg in self._queue.reclaim_stale(count=10):
                self._handle(msg.msg_id, msg.payload)
        except Exception:  # noqa: BLE001
            logger.exception("rca_reclaim_cycle_failed")

    def _handle(self, msg_id: str, payload: dict) -> None:
        try:
            evt = RCAResultEvent.model_validate(payload)
        except ValidationError as e:
            logger.error("invalid_rca_result msg_id=%s err=%s — ack-discard", msg_id, e)
            self._queue.ack(msg_id)
            return

        try:
            alert = alert_from_rca(evt, kibana_base_url=self.kibana_base_url)
            self.processor.handle(alert)
        except Exception:  # noqa: BLE001
            logger.exception("alert_processor_failed msg_id=%s rca_id=%s — leave_pending", msg_id, evt.rca_id)
            return

        self._queue.ack(msg_id)


# Helper: factory dùng từ worker.py để dễ inject test
def build_consumer(processor: AlertProcessor, kibana_base_url: str | None = None,
                   stop_event: threading.Event | None = None) -> RCAResultConsumer:
    return RCAResultConsumer(processor=processor, kibana_base_url=kibana_base_url,
                             stop_event=stop_event)


__all__ = ["RCAResultConsumer", "build_consumer"]
