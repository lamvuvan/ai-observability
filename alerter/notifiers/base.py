"""Common types cho notifiers."""

from __future__ import annotations

from dataclasses import dataclass


class NotifierError(RuntimeError):
    """Lỗi gửi alert (Slack/Jira). Caller catch để mark channel failed,
    audit log + tiếp tục channel khác."""


@dataclass(frozen=True)
class NotifyResult:
    success: bool
    ref: str | None = None         # vd Slack message ts hoặc Jira issue key
    error: str | None = None
    is_continuation: bool = False  # True nếu đây là follow-up trên ref cũ thay vì tạo mới


def slack_severity_color(severity: str) -> str:
    return {
        "CRITICAL": "#FF0000",  # red
        "HIGH":     "#FFA500",  # orange
        "MEDIUM":   "#FFD700",  # gold
        "LOW":      "#CCCCCC",  # gray
    }.get(severity, "#CCCCCC")


def severity_emoji(severity: str) -> str:
    return {
        "CRITICAL": ":rotating_light:",
        "HIGH":     ":warning:",
        "MEDIUM":   ":large_yellow_circle:",
        "LOW":      ":information_source:",
    }.get(severity, ":grey_question:")
