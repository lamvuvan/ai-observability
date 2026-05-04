"""Slack notifier — gửi qua incoming webhook URL.

Webhook URL của KiotViet đã gắn channel `#data-alerts`. Không cần (và không thể)
chỉ định channel khác từ payload.

Lưu ý kỹ thuật:
  - Incoming webhook KHÔNG trả `ts` của message → không thể trực tiếp post follow-up
    vào thread thuần qua webhook. Để hỗ trợ thread, nếu thấy `thread_ts` đã có trong
    AlertState thì payload thêm `thread_ts` vẫn hợp lệ với webhook (nếu app có
    `chat:write` scope mới hoạt động đúng — fallback: gửi message mới với reference
    "↳ continuation of <link>").
  - Block Kit nâng chất lượng hiển thị (severity color, button link).
"""

from __future__ import annotations

import json
import logging

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from alerter.config import settings
from alerter.notifiers.base import (
    NotifierError,
    NotifyResult,
    severity_emoji,
    slack_severity_color,
)
from alerter.schema import Alert

logger = logging.getLogger(__name__)


class SlackNotifier:
    def __init__(self, webhook_url: str | None = None) -> None:
        self.url = webhook_url or settings.slack_webhook_url

    @retry(
        retry=retry_if_exception_type((requests.ConnectionError, requests.Timeout)),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def post(
        self,
        alert: Alert,
        mention: str | None = None,
        is_continuation: bool = False,
        thread_ts: str | None = None,
    ) -> NotifyResult:
        body = self._build_payload(alert, mention=mention,
                                   is_continuation=is_continuation, thread_ts=thread_ts)
        try:
            resp = requests.post(self.url, json=body, timeout=10)
        except requests.RequestException as e:
            raise NotifierError(f"slack_request_failed: {e}") from e

        if resp.status_code != 200 or resp.text != "ok":
            # Webhook trả "ok" plain text khi success
            raise NotifierError(f"slack_http_{resp.status_code}: {resp.text[:200]}")

        # Webhook không trả ts → ref None nhưng success.
        return NotifyResult(success=True, ref=thread_ts, is_continuation=is_continuation)

    # ---- payload builder --------------------------------------------------

    def _build_payload(
        self,
        alert: Alert,
        mention: str | None,
        is_continuation: bool,
        thread_ts: str | None,
    ) -> dict:
        emoji = severity_emoji(alert.severity.value)
        color = slack_severity_color(alert.severity.value)

        header = f"{emoji} *[{alert.severity.value}]* {alert.title}"
        if mention:
            header = f"{mention} {header}"
        if is_continuation:
            header += "  _(continuation)_"

        # Context block: dag/task/run + cluster
        ctx_lines = []
        if alert.dag_id:
            ctx_lines.append(f"*DAG*: `{alert.dag_id}`")
        if alert.task_id:
            ctx_lines.append(f"*Task*: `{alert.task_id}`")
        if alert.run_id:
            ctx_lines.append(f"*Run*: `{alert.run_id}`")
        if alert.rca_category:
            ctx_lines.append(f"*Category*: `{alert.rca_category.value}`")
        ctx_lines.append(f"*Cluster*: `{alert.cluster}`/`{alert.env}`")

        actions: list[dict] = []
        if alert.es_doc_link:
            actions.append({
                "type": "button",
                "text": {"type": "plain_text", "text": "View RCA in Kibana"},
                "url": alert.es_doc_link,
            })
        if alert.kibana_url:
            actions.append({
                "type": "button",
                "text": {"type": "plain_text", "text": "Open Kibana"},
                "url": alert.kibana_url,
            })

        blocks: list[dict] = [
            {"type": "section", "text": {"type": "mrkdwn", "text": header}},
            {"type": "section", "text": {"type": "mrkdwn", "text": alert.summary}},
            {"type": "context", "elements": [{"type": "mrkdwn", "text": " · ".join(ctx_lines)}]},
        ]
        if alert.detail:
            # Slack hard cap ~3000 chars/text block. Cap an toàn 2800.
            detail = alert.detail[:2800]
            blocks.append({
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"```\n{detail}\n```"},
            })
        if actions:
            blocks.append({"type": "actions", "elements": actions})

        payload: dict = {
            "text": header,  # fallback for notifications
            "attachments": [{"color": color, "blocks": blocks}],
        }
        if thread_ts:
            payload["thread_ts"] = thread_ts
        return payload

    # ---- helper for tests / debug ----------------------------------------

    @staticmethod
    def serialize_payload(alert: Alert, mention: str | None = None) -> str:
        return json.dumps(SlackNotifier()._build_payload(alert, mention, False, None), indent=2)
