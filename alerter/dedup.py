"""Dedup state — Redis (cooldown lock) + Elasticsearch (durable state cho continuation).

Tại sao 2 lớp:
  - Redis: hot path, SET NX với TTL ngắn (cooldown) để check fast (sub-ms).
  - ES `alerts-state`: source of truth cho `slack_thread_ts` + `jira_issue_key` —
    nếu Redis bị flush (restart, OOM eviction), ta vẫn comment được vào Jira cũ.

Quy trình mỗi alert:
  1. ES `get` state theo dedup_key.
     - Nếu có → đây là continuation: dùng slack_thread_ts/jira_issue_key cũ.
     - Nếu không → đây là first fire.
  2. Redis SET NX `alert_dedup:{key}` với TTL = cooldown_seconds.
     - Trả `True` (vừa set được) → "open window", phép gửi alert mới.
     - Trả `False` (đã có) → "in cooldown", chỉ comment thay vì tạo mới ticket.
  3. Sau khi notifier xong → upsert ES state với refs (issue_key, thread_ts).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import redis
from elasticsearch import Elasticsearch, NotFoundError

from alerter.config import settings
from alerter.schema import AlertState, Severity

logger = logging.getLogger(__name__)


class Dedup:
    REDIS_KEY_PREFIX = "alert_dedup:"

    def __init__(self, redis_client: redis.Redis, es_client: Elasticsearch) -> None:
        self.r = redis_client
        self.es = es_client

    # ---- Redis cooldown lock ---------------------------------------------

    def acquire_window(self, dedup_key: str, ttl: int | None = None) -> bool:
        """SET NX. True = vừa mở 1 cửa sổ mới (chưa từng fire trong cooldown)."""
        key = self.REDIS_KEY_PREFIX + dedup_key
        ok = self.r.set(key, "1", nx=True, ex=ttl or settings.dedup_cooldown_seconds)
        return bool(ok)

    def reset_window(self, dedup_key: str) -> None:
        self.r.delete(self.REDIS_KEY_PREFIX + dedup_key)

    # ---- ES state --------------------------------------------------------

    def get_state(self, dedup_key: str) -> AlertState | None:
        try:
            resp = self.es.get(index=settings.es_alerts_state_index, id=dedup_key)
        except NotFoundError:
            return None
        return AlertState.model_validate(resp["_source"])

    def upsert_state(
        self,
        dedup_key: str,
        severity: Severity,
        last_alert_id: str,
        slack_thread_ts: str | None = None,
        jira_issue_key: str | None = None,
    ) -> AlertState:
        existing = self.get_state(dedup_key)
        now = datetime.now(tz=timezone.utc)
        if existing is None:
            state = AlertState(
                dedup_key=dedup_key,
                first_fired_at=now,
                last_fired_at=now,
                fire_count=1,
                last_severity=severity,
                state="OPEN",
                slack_thread_ts=slack_thread_ts,
                jira_issue_key=jira_issue_key,
                last_alert_id=last_alert_id,
                cluster=settings.cluster_label,
                env=settings.env_label,
            )
        else:
            state = existing.model_copy(update={
                "last_fired_at": now,
                "fire_count": existing.fire_count + 1,
                "last_severity": severity,
                "state": "OPEN",
                # Chỉ override refs nếu có giá trị mới (giữ lại refs cũ trong continuation)
                "slack_thread_ts": slack_thread_ts or existing.slack_thread_ts,
                "jira_issue_key": jira_issue_key or existing.jira_issue_key,
                "last_alert_id": last_alert_id,
            })

        self.es.index(
            index=settings.es_alerts_state_index,
            id=dedup_key,
            document=state.model_dump(mode="json"),
        )
        return state

    def close_state(self, dedup_key: str) -> None:
        existing = self.get_state(dedup_key)
        if existing is None:
            return
        closed = existing.model_copy(update={"state": "CLOSED"})
        self.es.index(
            index=settings.es_alerts_state_index,
            id=dedup_key,
            document=closed.model_dump(mode="json"),
        )
