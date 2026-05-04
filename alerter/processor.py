"""AlertProcessor — core của alerter, orchestrate route → dedup → notifiers → audit.

Cả 2 inbound (Redis consumer + HTTP webhook) đều normalize event thành `Alert`
và gọi `processor.handle(alert)`. Tất cả logic alert-once-per-window, fan-out
channels, audit log đều ở đây.

Stateless với input — state ở Redis + ES, dependency injected.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from elasticsearch import Elasticsearch

from alerter.config import settings
from alerter.dedup import Dedup
from alerter.notifiers import JiraNotifier, NotifierError, SlackNotifier
from alerter.router import route
from alerter.schema import (
    Alert,
    AlertAuditDoc,
    AlertState,
    Channel,
    Severity,
)

logger = logging.getLogger(__name__)


class AlertProcessor:
    def __init__(
        self,
        dedup: Dedup,
        slack: SlackNotifier,
        jira: JiraNotifier,
        es: Elasticsearch,
    ) -> None:
        self.dedup = dedup
        self.slack = slack
        self.jira = jira
        self.es = es

    def handle(self, alert: Alert) -> AlertAuditDoc:
        decision = route(alert)
        existing_state: AlertState | None = self.dedup.get_state(alert.dedup_key)
        in_cooldown = not self.dedup.acquire_window(alert.dedup_key)
        is_continuation = existing_state is not None and in_cooldown

        audit = AlertAuditDoc(
            alert_id=alert.alert_id,
            dedup_key=alert.dedup_key,
            source=alert.source,
            severity=alert.severity,
            title=alert.title,
            summary=alert.summary,
            detail=alert.detail,
            dag_id=alert.dag_id,
            task_id=alert.task_id,
            run_id=alert.run_id,
            rca_id=alert.rca_id,
            rca_category=alert.rca_category,
            es_doc_link=alert.es_doc_link,
            kibana_url=alert.kibana_url,
            channels_attempted=list(decision.channels),
            channels_succeeded=[],
            skip_reason=decision.skip_reason,
            is_continuation=is_continuation,
            cluster=alert.cluster,
            env=alert.env,
        )

        # Audit-only short-circuit (LOW severity hoặc dry-run)
        if all(c == Channel.AUDIT_ONLY for c in decision.channels) or not decision.channels:
            self._update_state_and_audit(alert, audit, existing_state, slack_ts=None, jira_key=None)
            logger.info("alert_audited_only rca_id=%s severity=%s reason=%s",
                        alert.rca_id, alert.severity, decision.skip_reason)
            return audit

        # ---- Slack ------------------------------------------------------
        slack_thread_ts = existing_state.slack_thread_ts if existing_state else None
        new_slack_ts: str | None = slack_thread_ts
        if Channel.SLACK in decision.channels:
            try:
                result = self.slack.post(
                    alert,
                    mention=decision.slack_mention,
                    is_continuation=is_continuation,
                    thread_ts=slack_thread_ts,
                )
                audit.channels_succeeded.append(Channel.SLACK)
                if result.ref:
                    new_slack_ts = result.ref
                audit.slack_thread_ts = new_slack_ts
            except NotifierError as e:
                logger.exception("slack_notifier_failed: %s", e)
                audit.error_messages.append(f"slack: {e}")

        # ---- Jira -------------------------------------------------------
        existing_jira = existing_state.jira_issue_key if existing_state else None
        final_jira_key: str | None = existing_jira
        if Channel.JIRA in decision.channels:
            try:
                if existing_jira and is_continuation:
                    res = self.jira.comment_issue(existing_jira, alert)
                    final_jira_key = res.ref or existing_jira
                else:
                    res = self.jira.create_issue(alert, priority=decision.jira_priority or "Medium")
                    final_jira_key = res.ref
                audit.channels_succeeded.append(Channel.JIRA)
                audit.jira_issue_key = final_jira_key
            except NotifierError as e:
                logger.exception("jira_notifier_failed: %s", e)
                audit.error_messages.append(f"jira: {e}")
                # Nếu comment fail vì 404 → fallback create mới
                if existing_jira and "404" in str(e):
                    try:
                        res = self.jira.create_issue(alert, priority=decision.jira_priority or "Medium")
                        final_jira_key = res.ref
                        audit.channels_succeeded.append(Channel.JIRA)
                        audit.jira_issue_key = final_jira_key
                        audit.error_messages.append(f"jira_recreated_after_404: {final_jira_key}")
                    except NotifierError as e2:
                        audit.error_messages.append(f"jira_recreate: {e2}")

        # ---- Persist state + audit -------------------------------------
        self._update_state_and_audit(alert, audit, existing_state,
                                     slack_ts=new_slack_ts, jira_key=final_jira_key)

        logger.info(
            "alert_handled severity=%s dedup=%s channels_ok=%s continuation=%s",
            alert.severity, alert.dedup_key, audit.channels_succeeded, is_continuation,
        )
        return audit

    # ---- helpers ---------------------------------------------------------

    def _update_state_and_audit(
        self,
        alert: Alert,
        audit: AlertAuditDoc,
        existing_state: AlertState | None,
        slack_ts: str | None,
        jira_key: str | None,
    ) -> None:
        # Bỏ qua state update nếu không có channel nào success VÀ là first fire
        # (tránh ghi state OPEN cho alert vô dụng) — vẫn audit.
        if existing_state or audit.channels_succeeded:
            try:
                self.dedup.upsert_state(
                    dedup_key=alert.dedup_key,
                    severity=alert.severity,
                    last_alert_id=alert.alert_id,
                    slack_thread_ts=slack_ts,
                    jira_issue_key=jira_key,
                )
            except Exception as e:  # noqa: BLE001
                logger.exception("dedup_upsert_failed: %s", e)
                audit.error_messages.append(f"dedup: {e}")

        try:
            doc = audit.model_dump(mode="json")
            doc["@timestamp"] = datetime.now(tz=timezone.utc).isoformat()
            self.es.index(
                index=settings.es_alerts_index,
                document=doc,
                op_type="create",
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("alerts_audit_index_failed: %s", e)


def severity_from_str(s: str) -> Severity:
    return Severity(s.upper())
