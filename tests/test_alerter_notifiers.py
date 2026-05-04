"""Test notifiers — kiểm tra payload Slack + Jira đúng format."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from alerter.notifiers import JiraNotifier, NotifierError, SlackNotifier
from alerter.schema import Alert, AlertSource, Severity
from rca.schema import RootCauseCategory


def _alert(severity=Severity.HIGH) -> Alert:
    return Alert(
        alert_id="a-1", dedup_key="rca:dag=d:task=t:cat=resource_exhaustion",
        source=AlertSource.RCA,
        fired_at=datetime(2026, 4, 21, 3, 15, tzinfo=timezone.utc),
        title="d.t — Resource exhaustion",
        summary="Spark executor lost due to OOM",
        severity=severity,
        dag_id="d", task_id="t", run_id="r",
        rca_id="rca-x", rca_category=RootCauseCategory.RESOURCE_EXHAUSTION,
        es_doc_link="https://kibana.test/app/discover#/?_a=...",
    )


# =============================================================================
# Slack
# =============================================================================

class _FakeResp:
    def __init__(self, code=200, text="ok"):
        self.status_code = code
        self.text = text


@patch("alerter.notifiers.slack.requests.post")
def test_slack_post_success(mock_post):
    mock_post.return_value = _FakeResp(200, "ok")
    notifier = SlackNotifier(webhook_url="https://hooks.slack.test/x")
    res = notifier.post(_alert(), mention="<!here>")
    assert res.success is True

    body = mock_post.call_args.kwargs["json"]
    assert "<!here>" in body["text"]
    assert body["attachments"][0]["color"] == "#FFA500"  # HIGH = orange
    blocks = body["attachments"][0]["blocks"]
    # Có ít nhất section header + summary + context
    types = [b["type"] for b in blocks]
    assert "section" in types
    assert "context" in types


@patch("alerter.notifiers.slack.requests.post")
def test_slack_post_critical_color(mock_post):
    mock_post.return_value = _FakeResp(200, "ok")
    SlackNotifier(webhook_url="x").post(_alert(Severity.CRITICAL))
    body = mock_post.call_args.kwargs["json"]
    assert body["attachments"][0]["color"] == "#FF0000"


@patch("alerter.notifiers.slack.requests.post")
def test_slack_post_non_ok_response_raises(mock_post):
    mock_post.return_value = _FakeResp(500, "internal error")
    with pytest.raises(NotifierError) as exc:
        SlackNotifier(webhook_url="x").post(_alert())
    assert "slack_http_500" in str(exc.value)


@patch("alerter.notifiers.slack.requests.post")
def test_slack_continuation_marker(mock_post):
    mock_post.return_value = _FakeResp(200, "ok")
    SlackNotifier(webhook_url="x").post(_alert(), is_continuation=True, thread_ts="123.456")
    body = mock_post.call_args.kwargs["json"]
    assert body["thread_ts"] == "123.456"
    assert "continuation" in body["text"]


# =============================================================================
# Jira
# =============================================================================

@patch("alerter.notifiers.jira.requests.post")
def test_jira_create_issue_returns_key(mock_post):
    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {"key": "DATA-1234", "id": "10001"}
    mock_post.return_value = mock_resp

    j = JiraNotifier(base_url="https://x.atlassian.net", email="b@k", api_token="t",
                     project_key="DATA", issue_type="Bug")
    res = j.create_issue(_alert(), priority="High")
    assert res.success and res.ref == "DATA-1234"

    body = mock_post.call_args.kwargs["json"]
    assert body["fields"]["project"]["key"] == "DATA"
    assert body["fields"]["issuetype"]["name"] == "Bug"
    assert body["fields"]["priority"]["name"] == "High"
    assert "[HIGH]" in body["fields"]["summary"]
    # Description là ADF doc, không phải string
    assert body["fields"]["description"]["type"] == "doc"
    # Labels có sanitize
    assert "ai-observability" in body["fields"]["labels"]
    assert "severity-high" in body["fields"]["labels"]
    assert "category-resource_exhaustion" in body["fields"]["labels"]


@patch("alerter.notifiers.jira.requests.post")
def test_jira_create_4xx_raises(mock_post):
    resp = MagicMock(); resp.status_code = 400; resp.text = '{"errorMessages":["bad"]}'
    mock_post.return_value = resp
    j = JiraNotifier(base_url="x", email="e", api_token="t")
    with pytest.raises(NotifierError) as exc:
        j.create_issue(_alert(), priority="Medium")
    assert "jira_create_http_400" in str(exc.value)


@patch("alerter.notifiers.jira.requests.post")
def test_jira_comment_uses_adf(mock_post):
    resp = MagicMock(); resp.status_code = 201
    mock_post.return_value = resp
    j = JiraNotifier(base_url="x", email="e", api_token="t")
    res = j.comment_issue("DATA-9", _alert())
    assert res.success and res.ref == "DATA-9" and res.is_continuation
    body = mock_post.call_args.kwargs["json"]
    assert body["body"]["type"] == "doc"
    assert "Continuation" in body["body"]["content"][0]["content"][0]["text"]


@patch("alerter.notifiers.jira.requests.post")
def test_jira_comment_404_raises_for_recovery(mock_post):
    resp = MagicMock(); resp.status_code = 404; resp.text = "not found"
    mock_post.return_value = resp
    j = JiraNotifier(base_url="x", email="e", api_token="t")
    with pytest.raises(NotifierError) as exc:
        j.comment_issue("DATA-DELETED", _alert())
    assert "jira_comment_404" in str(exc.value)
