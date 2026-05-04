"""Severity routing engine.

Bảng routing chốt với user (Story 3 — Q3 "Slack mọi level + Jira HIGH/CRITICAL"):

| Severity   | Slack | Jira | Slack mention | Jira priority |
|------------|-------|------|---------------|---------------|
| CRITICAL   | YES   | YES  | <!here>       | Highest       |
| HIGH       | YES   | YES  | none          | High          |
| MEDIUM     | YES   | NO   | none          | —             |
| LOW        | NO*   | NO   | none          | —             |

*LOW vẫn ghi audit vào ES `alerts-*` để truy vết, không phát ra ngoài.

Module này pure-function — không I/O. Test dễ.
"""

from __future__ import annotations

from alerter.config import settings
from alerter.schema import Alert, Channel, RoutingDecision, Severity


# Mapping cố định, đặt cấp module để vừa code vừa test dễ inspect
_SEVERITY_TABLE: dict[Severity, dict] = {
    Severity.CRITICAL: {
        "channels": [Channel.SLACK, Channel.JIRA],
        "slack_mention": "<!here>",
        "jira_priority": "Highest",
    },
    Severity.HIGH: {
        "channels": [Channel.SLACK, Channel.JIRA],
        "slack_mention": None,
        "jira_priority": "High",
    },
    Severity.MEDIUM: {
        "channels": [Channel.SLACK],
        "slack_mention": None,
        "jira_priority": None,
    },
    Severity.LOW: {
        "channels": [],
        "slack_mention": None,
        "jira_priority": None,
    },
}


def route(alert: Alert) -> RoutingDecision:
    base = _SEVERITY_TABLE[alert.severity].copy()
    channels: list[Channel] = list(base["channels"])
    skip_reason: str | None = None

    if not channels:
        if settings.enable_low_severity_audit:
            channels = [Channel.AUDIT_ONLY]
            skip_reason = "severity_low_audit_only"
        else:
            skip_reason = "severity_low_drop"

    decision = RoutingDecision(
        channels=channels,
        slack_mention=base["slack_mention"],
        jira_priority=base["jira_priority"],
        skip_reason=skip_reason,
    )
    if settings.slack_dry_run and Channel.SLACK in decision.channels:
        decision.channels = [c for c in decision.channels if c != Channel.SLACK] + [Channel.AUDIT_ONLY]
        decision.skip_reason = (decision.skip_reason or "") + ";slack_dry_run"
    if settings.jira_dry_run and Channel.JIRA in decision.channels:
        decision.channels = [c for c in decision.channels if c != Channel.JIRA] + [Channel.AUDIT_ONLY]
        decision.skip_reason = (decision.skip_reason or "") + ";jira_dry_run"
    # Loại bỏ Channel.AUDIT_ONLY trùng
    seen = set()
    decision.channels = [c for c in decision.channels if not (c in seen or seen.add(c))]
    return decision
