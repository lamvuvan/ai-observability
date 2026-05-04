"""Long-running RCA worker process.

Vòng đời:
  1. Connect Redis + ES, ensure consumer group `rca-workers` tồn tại.
  2. Poll `rca:tasks` (block 5s). Đồng thời mỗi 60s thử reclaim message stale.
  3. Với mỗi task → RCAAgent.handle() → ack.
  4. Lỗi xử lý: log + KHÔNG ack (Redis Streams sẽ giữ pending → reclaim sau).
     Trừ lỗi `pydantic.ValidationError` trên payload (data lỗi → ack-discard).

Chạy production: systemd unit `rca-worker.service` (xem deploy/).
Chạy dev: `python -m rca.worker` hoặc `rca-worker`.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import time
from types import FrameType

from elasticsearch import Elasticsearch
from pydantic import ValidationError

from rca.agent import RCAAgent
from rca.config import settings
from rca.llm_client import RCALLMClient
from rca.queue import RedisStreamQueue
from rca.schema import RCATask
from rca.storage import RCAStorage

logger = logging.getLogger("rca.worker")


_RUNNING = True
_RECLAIM_INTERVAL_S = 60


def _install_signal_handlers() -> None:
    def _shutdown(signum: int, _frame: FrameType | None) -> None:
        global _RUNNING
        logger.warning("Received signal %d, draining current task and exiting…", signum)
        _RUNNING = False

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)


def _build_es() -> Elasticsearch:
    return Elasticsearch(
        hosts=settings.es_hosts,
        basic_auth=(settings.es_username, settings.es_password),
        verify_certs=settings.es_verify_certs,
        request_timeout=settings.es_request_timeout_s,
    )


def _build_queues() -> tuple[RedisStreamQueue, RedisStreamQueue]:
    tasks = RedisStreamQueue(
        redis_url=settings.redis_url,
        stream=settings.redis_stream_tasks,
        consumer_group=settings.redis_consumer_group,
        consumer_name=settings.redis_consumer_name,
        max_pending_minutes=settings.redis_max_pending_minutes,
    )
    results = RedisStreamQueue(
        redis_url=settings.redis_url,
        stream=settings.redis_stream_results,
    )
    tasks.ensure_group()
    return tasks, results


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    _install_signal_handlers()

    es = _build_es()
    tasks_q, results_q = _build_queues()
    llm = RCALLMClient()
    storage = RCAStorage(es=es, results_queue=results_q)
    agent = RCAAgent(es_client=es, llm=llm, storage=storage)

    logger.info(
        "RCA worker started. consumer=%s/%s stream=%s model=%s",
        settings.redis_consumer_group, settings.redis_consumer_name,
        settings.redis_stream_tasks, settings.openai_model,
    )

    last_reclaim = 0.0
    global _RUNNING
    while _RUNNING:
        # Periodic reclaim of stale messages (worker crash giữa LLM call)
        if time.time() - last_reclaim > _RECLAIM_INTERVAL_S:
            try:
                for msg in tasks_q.reclaim_stale(count=10):
                    _process(agent, tasks_q, msg.msg_id, msg.payload)
            except Exception:  # noqa: BLE001
                logger.exception("Reclaim cycle failed")
            last_reclaim = time.time()

        # Normal consume
        try:
            for msg in tasks_q.consume(count=1, block_ms=settings.redis_block_ms):
                _process(agent, tasks_q, msg.msg_id, msg.payload)
        except Exception:  # noqa: BLE001
            logger.exception("Consume cycle failed; backing off 5s")
            time.sleep(5)

    logger.info("RCA worker exited cleanly")
    return 0


def _process(agent: RCAAgent, tasks_q: RedisStreamQueue, msg_id: str, payload: dict) -> None:
    try:
        task = RCATask.model_validate(payload)
    except ValidationError as e:
        logger.error("Invalid RCATask payload msg_id=%s: %s — ack-discard", msg_id, e)
        tasks_q.ack(msg_id)
        return

    try:
        agent.handle(task)
    except Exception:  # noqa: BLE001
        # KHÔNG ack — message vẫn pending → reclaim sau, hoặc operator can thiệp.
        logger.exception("RCA failed rca_id=%s msg_id=%s — leaving pending", task.task_id_correlation, msg_id)
        return

    tasks_q.ack(msg_id)


if __name__ == "__main__":
    sys.exit(main())
