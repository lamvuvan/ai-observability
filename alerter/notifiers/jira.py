"""Jira notifier — REST API v3 (Atlassian Cloud).

Hai operation:
  - `create_issue(alert, priority)` → trả `issue_key` (vd "DATA-1234")
  - `comment_issue(issue_key, alert)` → cho continuation alert

Auth: HTTP Basic với (email, api_token) — chuẩn Atlassian Cloud.

Payload create dùng ADF (Atlassian Document Format) v1 cho description, không dùng
markdown vì Cloud REST v3 không hỗ trợ wiki markup từ tháng 11/2024.
"""

from __future__ import annotations

import logging
from typing import Any

import requests
from requests.auth import HTTPBasicAuth
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from alerter.config import settings
from alerter.notifiers.base import NotifierError, NotifyResult
from alerter.schema import Alert

logger = logging.getLogger(__name__)


class JiraNotifier:
    def __init__(
        self,
        base_url: str | None = None,
        email: str | None = None,
        api_token: str | None = None,
        project_key: str | None = None,
        issue_type: str | None = None,
        default_assignee: str | None = None,
    ) -> None:
        self.base_url = (base_url or settings.jira_base_url).rstrip("/")
        self.auth = HTTPBasicAuth(
            email or settings.jira_email,
            api_token or settings.jira_api_token,
        )
        self.project_key = project_key or settings.jira_project_key
        self.issue_type = issue_type or settings.jira_issue_type
        self.default_assignee = default_assignee or settings.jira_default_assignee_account_id

    # ---- create -----------------------------------------------------------

    @retry(
        retry=retry_if_exception_type((requests.ConnectionError, requests.Timeout)),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def create_issue(self, alert: Alert, priority: str) -> NotifyResult:
        payload = self._build_create_payload(alert, priority)
        url = f"{self.base_url}/rest/api/3/issue"
        try:
            resp = requests.post(url, json=payload, auth=self.auth, timeout=15)
        except requests.RequestException as e:
            raise NotifierError(f"jira_request_failed: {e}") from e

        if resp.status_code not in (200, 201):
            raise NotifierError(f"jira_create_http_{resp.status_code}: {resp.text[:500]}")

        data = resp.json()
        return NotifyResult(success=True, ref=data["key"])

    def _build_create_payload(self, alert: Alert, priority: str) -> dict[str, Any]:
        summary = f"[{alert.severity.value}] {alert.title}"[:240]
        description_adf = _adf_description(alert)

        fields: dict[str, Any] = {
            "project":     {"key": self.project_key},
            "issuetype":   {"name": self.issue_type},
            "summary":     summary,
            "description": description_adf,
            "priority":    {"name": priority},
            "labels": _labels_for(alert),
        }
        if self.default_assignee:
            fields["assignee"] = {"accountId": self.default_assignee}
        return {"fields": fields}

    # ---- comment ----------------------------------------------------------

    @retry(
        retry=retry_if_exception_type((requests.ConnectionError, requests.Timeout)),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def comment_issue(self, issue_key: str, alert: Alert) -> NotifyResult:
        url = f"{self.base_url}/rest/api/3/issue/{issue_key}/comment"
        body = {
            "body": _adf_comment(alert),
        }
        try:
            resp = requests.post(url, json=body, auth=self.auth, timeout=15)
        except requests.RequestException as e:
            raise NotifierError(f"jira_request_failed: {e}") from e

        if resp.status_code == 404:
            # Ticket cũ đã bị xoá / move project → caller phải tạo mới
            raise NotifierError(f"jira_comment_404: issue {issue_key} not found")
        if resp.status_code not in (200, 201):
            raise NotifierError(f"jira_comment_http_{resp.status_code}: {resp.text[:500]}")
        return NotifyResult(success=True, ref=issue_key, is_continuation=True)


# =============================================================================
# ADF helpers — Atlassian Document Format v1
# =============================================================================

def _adf_description(alert: Alert) -> dict[str, Any]:
    nodes: list[dict] = [
        _adf_paragraph_strong(alert.summary),
    ]
    # Context table
    rows: list[tuple[str, str]] = []
    if alert.dag_id:        rows.append(("DAG",      alert.dag_id))
    if alert.task_id:       rows.append(("Task",     alert.task_id))
    if alert.run_id:        rows.append(("Run",      alert.run_id))
    if alert.rca_category:  rows.append(("Category", alert.rca_category.value))
    if alert.rca_id:        rows.append(("RCA ID",   alert.rca_id))
    rows.append(("Cluster", f"{alert.cluster}/{alert.env}"))
    rows.append(("Fired at", alert.fired_at.isoformat()))
    rows.append(("Source",  alert.source.value))
    if rows:
        nodes.append(_adf_bullet_list([f"*{k}*: {v}" for k, v in rows]))

    # Detail block
    if alert.detail:
        nodes.append(_adf_codeblock(alert.detail[:8000]))

    # Links
    link_paragraph_text: list[str] = []
    if alert.es_doc_link:  link_paragraph_text.append(f"RCA: {alert.es_doc_link}")
    if alert.kibana_url:   link_paragraph_text.append(f"Kibana: {alert.kibana_url}")
    if link_paragraph_text:
        nodes.append(_adf_paragraph(" · ".join(link_paragraph_text)))

    return {"version": 1, "type": "doc", "content": nodes}


def _adf_comment(alert: Alert) -> dict[str, Any]:
    return {
        "version": 1,
        "type": "doc",
        "content": [
            _adf_paragraph_strong(f"[Continuation, severity={alert.severity.value}]"),
            _adf_paragraph(alert.summary),
            _adf_paragraph(f"Fired again at {alert.fired_at.isoformat()}"),
        ],
    }


def _adf_paragraph(text: str) -> dict[str, Any]:
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def _adf_paragraph_strong(text: str) -> dict[str, Any]:
    return {
        "type": "paragraph",
        "content": [{"type": "text", "text": text, "marks": [{"type": "strong"}]}],
    }


def _adf_bullet_list(items: list[str]) -> dict[str, Any]:
    return {
        "type": "bulletList",
        "content": [
            {"type": "listItem", "content": [_adf_paragraph(item)]}
            for item in items
        ],
    }


def _adf_codeblock(code: str, language: str = "text") -> dict[str, Any]:
    return {
        "type": "codeBlock",
        "attrs": {"language": language},
        "content": [{"type": "text", "text": code}],
    }


def _labels_for(alert: Alert) -> list[str]:
    labels = ["ai-observability", f"severity-{alert.severity.value.lower()}",
              f"source-{alert.source.value}", f"cluster-{alert.cluster}"]
    if alert.dag_id:
        # Jira labels không cho ký tự đặc biệt — sanitize.
        labels.append("dag-" + alert.dag_id.replace(" ", "_").replace(":", "_"))
    if alert.rca_category:
        labels.append("category-" + alert.rca_category.value)
    return labels
