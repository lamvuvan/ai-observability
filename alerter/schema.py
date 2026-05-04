"""Pydantic schemas cho alerter pipeline.

`Alert`            — internal canonical event sau khi đã normalize từ RCA hoặc proactive.
`ProactiveAlertIn` — payload Kibana webhook gửi vào (HTTP body).
`AlertState`       — record trong ES `alerts-state` (1 doc per dedup_key, mutable).
`AlertAuditDoc`    — record trong ES data stream `alerts-*` (immutable, mọi fire).
`RoutingDecision`  — kết quả từ Router (severity → channels) đã được consume.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# Re-use enum từ Story 2 để Story 4 dashboard query 1 nguồn
from rca.schema import RootCauseCategory, Severity


class AlertSource(str, Enum):
    RCA = "rca"
    PROACTIVE = "proactive"


class Channel(str, Enum):
    SLACK = "slack"
    JIRA = "jira"
    AUDIT_ONLY = "audit_only"


# =============================================================================
# Inbound — proactive webhook
# =============================================================================

class ProactiveAlertIn(BaseModel):
    """Payload Kibana alerting rules POST tới `/webhook/proactive`.

    Kibana trong action template có thể substitute `{{rule.name}}`,
    `{{context.message}}`, etc. — see kibana/rules/*.ndjson.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    rule_name: str = Field(..., description="Kibana rule name, dùng làm dedup_key prefix")
    rule_id: str | None = None
    severity: Severity
    summary: str = Field(..., max_length=500)
    detail: str | None = Field(default=None, max_length=4000)
    grouping_key: str = Field(..., description="vd 'dag_id=etl_sales' để dedup theo group")
    fired_at: datetime
    metric_value: float | None = None
    metric_threshold: float | None = None
    kibana_url: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict, description="Free-form context")


# =============================================================================
# Internal canonical
# =============================================================================

class Alert(BaseModel):
    """Canonical alert sau normalize. Mọi xử lý dưới (route, dedup, notify) đều
    nhận object này — không quan tâm nguồn gốc RCA hay Kibana."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1

    # Identity
    alert_id: str            # uuid4
    dedup_key: str           # vd "rca:dag=x:task=y:cat=resource_exhaustion"
    source: AlertSource
    fired_at: datetime

    # Display
    title: str = Field(..., max_length=200)
    summary: str = Field(..., max_length=500)
    detail: str | None = Field(default=None, max_length=4000)

    # Severity routing
    severity: Severity

    # Linkage cho UI / Jira / Slack
    dag_id: str | None = None
    task_id: str | None = None
    run_id: str | None = None
    rca_id: str | None = None
    rca_category: RootCauseCategory | None = None
    es_doc_link: str | None = None
    kibana_url: str | None = None

    # Free-form
    extra: dict[str, Any] = Field(default_factory=dict)

    cluster: str = "kv-dwh-prod"
    env: str = "prod"


# =============================================================================
# Routing
# =============================================================================

class RoutingDecision(BaseModel):
    channels: list[Channel]
    slack_mention: str | None = None  # vd "<!here>" cho CRITICAL
    jira_priority: Literal["Highest", "High", "Medium", "Low"] | None = None
    skip_reason: str | None = None    # nếu list channels rỗng


# =============================================================================
# State (ES `alerts-state`, mutable)
# =============================================================================

class AlertState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dedup_key: str
    first_fired_at: datetime
    last_fired_at: datetime
    fire_count: int = 1
    last_severity: Severity
    state: Literal["OPEN", "CLOSED"] = "OPEN"

    # Refs cho continuation
    slack_thread_ts: str | None = None  # post follow-up vào thread
    jira_issue_key: str | None = None   # comment thay vì tạo mới
    last_alert_id: str

    cluster: str = "kv-dwh-prod"
    env: str = "prod"


# =============================================================================
# Audit (ES data stream `alerts-*`, immutable)
# =============================================================================

class AlertAuditDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1

    alert_id: str
    dedup_key: str
    source: AlertSource
    severity: Severity
    title: str
    summary: str
    detail: str | None = None

    dag_id: str | None = None
    task_id: str | None = None
    run_id: str | None = None
    rca_id: str | None = None
    rca_category: RootCauseCategory | None = None
    es_doc_link: str | None = None
    kibana_url: str | None = None

    # What we did
    channels_attempted: list[Channel] = Field(default_factory=list)
    channels_succeeded: list[Channel] = Field(default_factory=list)
    skip_reason: str | None = None
    is_continuation: bool = False  # True khi dedup hit, đã có ticket/thread cũ
    slack_thread_ts: str | None = None
    jira_issue_key: str | None = None

    error_messages: list[str] = Field(default_factory=list)

    cluster: str = "kv-dwh-prod"
    env: str = "prod"
