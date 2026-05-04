"""Flask app — HTTP receiver cho Kibana alerting rules.

Endpoints:
  POST /webhook/proactive   — payload `ProactiveAlertIn`. Auth: Bearer token.
  GET  /healthz             — liveness, không cần auth.
  GET  /readyz              — readiness (check ES + Redis up).

Kibana rule action template phải set header `Authorization: Bearer <ALERTER_WEBHOOK_TOKEN>`.
"""

from __future__ import annotations

import logging

from flask import Flask, jsonify, request
from pydantic import ValidationError

from alerter.config import settings
from alerter.processor import AlertProcessor
from alerter.schema import ProactiveAlertIn
from alerter.sources import alert_from_proactive

logger = logging.getLogger(__name__)


def create_app(processor: AlertProcessor) -> Flask:
    app = Flask("alerter")
    app.config["processor"] = processor

    @app.get("/healthz")
    def healthz():
        return jsonify(status="ok"), 200

    @app.get("/readyz")
    def readyz():
        try:
            processor.es.ping()
            processor.dedup.r.ping()
            return jsonify(status="ok"), 200
        except Exception as e:  # noqa: BLE001
            return jsonify(status="degraded", error=str(e)[:200]), 503

    @app.post("/webhook/proactive")
    def proactive():
        if not _check_auth():
            return jsonify(error="unauthorized"), 401
        try:
            payload = request.get_json(force=True, silent=False)
        except Exception as e:  # noqa: BLE001
            return jsonify(error="bad_json", detail=str(e)[:200]), 400

        try:
            inbound = ProactiveAlertIn.model_validate(payload)
        except ValidationError as e:
            logger.warning("proactive_invalid_payload: %s", e)
            return jsonify(error="invalid_payload", details=e.errors()), 400

        try:
            alert = alert_from_proactive(inbound)
            audit = processor.handle(alert)
        except Exception as e:  # noqa: BLE001
            logger.exception("proactive_handle_failed")
            return jsonify(error="processor_failed", detail=str(e)[:200]), 500

        return jsonify(
            ok=True,
            alert_id=alert.alert_id,
            dedup_key=alert.dedup_key,
            channels_succeeded=[c.value for c in audit.channels_succeeded],
            is_continuation=audit.is_continuation,
            jira_issue_key=audit.jira_issue_key,
        ), 202

    return app


def _check_auth() -> bool:
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        return False
    token = auth.split(None, 1)[1].strip()
    # Compare hằng-thời gian không quan trọng lắm cho bearer admin nội bộ — vẫn dùng cho an toàn
    return _consteq(token, settings.webhook_token)


def _consteq(a: str, b: str) -> bool:
    if len(a) != len(b):
        return False
    rv = 0
    for x, y in zip(a, b, strict=False):
        rv |= ord(x) ^ ord(y)
    return rv == 0
