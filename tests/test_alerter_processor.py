"""Test AlertProcessor — happy path + dedup + Jira fallback."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import fakeredis
import pytest

from alerter.dedup import Dedup
from alerter.notifiers import NotifierError, NotifyResult
from alerter.processor import AlertProcessor
from alerter.schema import (
    Alert,
    AlertSource,
    Channel,
    Severity,
)
from rca.schema import RootCauseCategory


@pytest.fixture()
def proc():
    es = MagicMock()
    # default state: NotFound
    from elasticsearch import NotFoundError
    es.get.side_effect = NotFoundError("nf", meta=None, body={})
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    dedup = Dedup(redis_client=redis_client, es_client=es)
    slack = MagicMock()
    jira = MagicMock()
    p = AlertProcessor(dedup=dedup, slack=slack, jira=jira, es=es)
    return p, es, redis_client, slack, jira


def _alert(severity=Severity.HIGH, dedup_key="rca:dag=d:task=t:cat=resource_exhaustion") -> Alert:
    return Alert(
        alert_id="a-1", dedup_key=dedup_key, source=AlertSource.RCA,
        fired_at=datetime.now(tz=timezone.utc),
        title="t", summary="s", severity=severity,
        dag_id="d", task_id="t", run_id="r", rca_id="rca-1",
        rca_category=RootCauseCategory.RESOURCE_EXHAUSTION,
    )


def test_high_severity_fires_slack_and_jira(proc):
    p, es, _r, slack, jira = proc
    slack.post.return_value = NotifyResult(success=True, ref=None)
    jira.create_issue.return_value = NotifyResult(success=True, ref="DATA-1234")

    audit = p.handle(_alert(Severity.HIGH))
    assert Channel.SLACK in audit.channels_succeeded
    assert Channel.JIRA in audit.channels_succeeded
    assert audit.jira_issue_key == "DATA-1234"
    assert audit.is_continuation is False
    slack.post.assert_called_once()
    jira.create_issue.assert_called_once()


def test_medium_severity_only_slack(proc):
    p, _es, _r, slack, jira = proc
    slack.post.return_value = NotifyResult(success=True)
    audit = p.handle(_alert(Severity.MEDIUM))
    assert Channel.SLACK in audit.channels_succeeded
    assert Channel.JIRA not in audit.channels_succeeded
    jira.create_issue.assert_not_called()


def test_low_severity_audit_only(proc):
    p, _es, _r, slack, jira = proc
    audit = p.handle(_alert(Severity.LOW))
    slack.post.assert_not_called()
    jira.create_issue.assert_not_called()
    assert audit.skip_reason == "severity_low_audit_only"


def test_continuation_dedup_comments_existing_jira(proc):
    """Lần 2 fire trong cooldown → comment thay vì create."""
    p, es, _r, slack, jira = proc
    slack.post.return_value = NotifyResult(success=True)
    jira.create_issue.return_value = NotifyResult(success=True, ref="DATA-1234")

    # First fire → creates
    p.handle(_alert(Severity.HIGH))
    assert jira.create_issue.call_count == 1

    # Second fire: state exists with jira_issue_key
    es.get.side_effect = None
    es.get.return_value = {
        "_source": {
            "dedup_key": "rca:dag=d:task=t:cat=resource_exhaustion",
            "first_fired_at": datetime.now(tz=timezone.utc).isoformat(),
            "last_fired_at": datetime.now(tz=timezone.utc).isoformat(),
            "fire_count": 1, "last_severity": "HIGH", "state": "OPEN",
            "slack_thread_ts": None, "jira_issue_key": "DATA-1234",
            "last_alert_id": "a-1", "cluster": "kv-dwh-prod", "env": "prod",
        }
    }
    jira.comment_issue.return_value = NotifyResult(success=True, ref="DATA-1234", is_continuation=True)

    audit2 = p.handle(_alert(Severity.HIGH))
    assert audit2.is_continuation is True
    assert jira.comment_issue.call_count == 1
    # create_issue NOT called again
    assert jira.create_issue.call_count == 1


def test_jira_404_recovers_by_creating_new(proc):
    """Ticket cũ bị xoá → comment 404 → fallback create mới."""
    p, es, _r, slack, jira = proc
    slack.post.return_value = NotifyResult(success=True)

    # state exists with stale jira_issue_key + cooldown active
    p.dedup.acquire_window("rca:dag=d:task=t:cat=resource_exhaustion", ttl=60)
    es.get.side_effect = None
    es.get.return_value = {
        "_source": {
            "dedup_key": "rca:dag=d:task=t:cat=resource_exhaustion",
            "first_fired_at": datetime.now(tz=timezone.utc).isoformat(),
            "last_fired_at": datetime.now(tz=timezone.utc).isoformat(),
            "fire_count": 1, "last_severity": "HIGH", "state": "OPEN",
            "slack_thread_ts": None, "jira_issue_key": "DATA-DELETED",
            "last_alert_id": "x", "cluster": "kv-dwh-prod", "env": "prod",
        }
    }
    jira.comment_issue.side_effect = NotifierError("jira_comment_404: issue DATA-DELETED not found")
    jira.create_issue.return_value = NotifyResult(success=True, ref="DATA-NEW")

    audit = p.handle(_alert(Severity.HIGH))
    assert audit.jira_issue_key == "DATA-NEW"
    assert any("jira_comment_404" in m or "jira_recreated" in m for m in audit.error_messages)
    assert Channel.JIRA in audit.channels_succeeded


def test_slack_failure_does_not_block_jira(proc):
    p, _es, _r, slack, jira = proc
    slack.post.side_effect = NotifierError("slack_http_500")
    jira.create_issue.return_value = NotifyResult(success=True, ref="DATA-9")

    audit = p.handle(_alert(Severity.HIGH))
    assert Channel.SLACK not in audit.channels_succeeded
    assert Channel.JIRA in audit.channels_succeeded
    assert any("slack" in e for e in audit.error_messages)


def test_audit_doc_indexed(proc):
    p, es, _r, slack, jira = proc
    slack.post.return_value = NotifyResult(success=True)
    jira.create_issue.return_value = NotifyResult(success=True, ref="DATA-1")
    p.handle(_alert(Severity.HIGH))

    # es.index được gọi với index=alerts-events + op_type=create
    create_calls = [c for c in es.index.call_args_list
                    if c.kwargs.get("op_type") == "create"]
    assert len(create_calls) >= 1
    assert create_calls[0].kwargs["index"] == "alerts-events"
