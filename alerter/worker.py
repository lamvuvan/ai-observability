"""Alerter worker — entry point.

Chạy đồng thời:
  - Background thread: RCA result consumer (Redis stream `rca:results`)
  - Foreground: Flask HTTP server cho Kibana webhook (gunicorn-friendly)

Production: dùng gunicorn (xem deploy/alerter.service).
Dev: `python -m alerter.worker` chạy với Werkzeug dev server.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
from types import FrameType

import redis
from elasticsearch import Elasticsearch

from alerter.config import settings
from alerter.consumer import build_consumer
from alerter.dedup import Dedup
from alerter.notifiers import JiraNotifier, SlackNotifier
from alerter.processor import AlertProcessor
from alerter.webhook import create_app

logger = logging.getLogger("alerter.worker")

_STOP = threading.Event()


def _install_signal_handlers() -> None:
    def _shutdown(signum: int, _frame: FrameType | None) -> None:
        logger.warning("received_signal=%d, draining…", signum)
        _STOP.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)


def _build_processor() -> AlertProcessor:
    es = Elasticsearch(
        hosts=settings.es_hosts,
        basic_auth=(settings.es_username, settings.es_password),
        verify_certs=settings.es_verify_certs,
        request_timeout=settings.es_request_timeout_s,
    )
    redis_client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    dedup = Dedup(redis_client=redis_client, es_client=es)
    slack = SlackNotifier()
    jira = JiraNotifier()
    return AlertProcessor(dedup=dedup, slack=slack, jira=jira, es=es)


def build_wsgi_app():
    """Entry cho gunicorn: `gunicorn 'alerter.worker:build_wsgi_app()' --workers 2`.

    Lưu ý: trong production dùng gunicorn, consumer thread sẽ start trong worker
    process khi Flask app init. Mỗi gunicorn worker → 1 consumer instance là OK
    vì Redis consumer group tự load-balance.
    """
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    processor = _build_processor()
    consumer = build_consumer(
        processor=processor,
        kibana_base_url=os.environ.get("ALERTER_KIBANA_BASE_URL"),
        stop_event=_STOP,
    )
    consumer.start_in_thread()
    app = create_app(processor)
    logger.info("alerter_wsgi_app_ready stream=%s slack_dry=%s jira_dry=%s",
                settings.redis_stream_results, settings.slack_dry_run, settings.jira_dry_run)
    return app


def main() -> int:
    _install_signal_handlers()
    app = build_wsgi_app()
    logger.info("alerter_starting_dev_server host=%s port=%d", settings.http_host, settings.http_port)
    # Dev server only — production dùng gunicorn
    app.run(host=settings.http_host, port=settings.http_port, threaded=True, use_reloader=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
