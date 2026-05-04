"""Pydantic schemas cho RCA pipeline.

- `RCATask`     : payload Airflow callback push vào Redis stream `rca:tasks`
- `RCAReport`   : structured output cuối cùng từ LLM (cũng là document ghi vào ES)
- `RCAResultEvent`: payload đẩy ra `rca:results` cho Story 3 (Slack/Jira) consume
- `LogHit`      : kết quả từ tool `search_logs`
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


# =============================================================================
# Inbound — Airflow callback → queue
# =============================================================================

class RCATask(BaseModel):
    """Payload Airflow callback push vào Redis stream `rca:tasks`.

    Giữ nhỏ, không kèm log content vì worker tự query ES.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    task_id_correlation: str = Field(..., description="UUID4 unique cho mỗi RCA task")
    occurred_at: datetime

    # Airflow context
    dag_id: str
    task_id: str
    run_id: str
    try_number: int
    map_index: int = -1
    execution_date: datetime | None = None
    operator: str | None = None  # vd "BashOperator", "SparkSubmitOperator"

    # Failure detail
    exception_class: str | None = None
    exception_message: str | None = None
    exception_traceback: str | None = None  # cap ở 8KB phía callback

    # Host
    hostname: str
    log_url: str | None = None  # Airflow UI URL
    cluster: str = "kv-dwh-prod"
    env: str = "prod"


# =============================================================================
# Tools — log search
# =============================================================================

class LogHit(BaseModel):
    timestamp: datetime
    service_type: str
    service_node: str
    host: str
    log_level: str
    logger: str | None = None
    message: str
    extra: dict[str, Any] = Field(default_factory=dict)  # airflow.*, spark.*, hdfs.*


# =============================================================================
# Outbound — RCA report (cũng là ES document)
# =============================================================================

class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class RootCauseCategory(str, Enum):
    """Taxonomy giữ stable để Story 4 dashboard groupby được."""

    DATA_QUALITY = "data_quality"        # null, schema mismatch, duplicate keys
    UPSTREAM_FAILURE = "upstream_failure"  # dependency task/source unavailable
    RESOURCE_EXHAUSTION = "resource_exhaustion"  # OOM, disk full, executor lost
    TIMEOUT = "timeout"
    PERMISSION = "permission"
    CODE_BUG = "code_bug"
    CONFIG_ERROR = "config_error"
    EXTERNAL_API = "external_api"
    NETWORK = "network"
    HDFS_ISSUE = "hdfs_issue"
    SPARK_ISSUE = "spark_issue"
    UNKNOWN = "unknown"                  # LLM không đủ tự tin


class Evidence(BaseModel):
    source: str = Field(..., description="vd 'logs-airflow-worker' hoặc 'logs-spark-executor'")
    timestamp: datetime
    excerpt: str = Field(..., max_length=2000)
    why_relevant: str = Field(..., max_length=500)


class SuggestedAction(BaseModel):
    title: str = Field(..., max_length=120)
    detail: str = Field(..., max_length=1000)
    owner_hint: str | None = None  # 'data-platform' | 'dag-owner' | 'sre' …


class RCAReport(BaseModel):
    """Structured output mà LLM phải trả về.

    Field type/enum đồng bộ với ES mapping (`elasticsearch/component-templates/rca-reports-fields.json`).
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1

    # Linkage
    rca_id: str  # = RCATask.task_id_correlation
    dag_id: str
    task_id: str
    run_id: str
    try_number: int
    occurred_at: datetime

    # Verdict
    summary: str = Field(..., max_length=500, description="1–2 câu tóm tắt root cause")
    root_cause_category: RootCauseCategory
    severity: Severity
    confidence: float = Field(..., ge=0.0, le=1.0)
    is_transient: bool = Field(
        ...,
        description="True nếu likely fix bằng retry (network blip, temp resource issue)",
    )

    # Evidence
    evidence: list[Evidence] = Field(default_factory=list, max_length=10)

    # Action
    suggested_actions: list[SuggestedAction] = Field(default_factory=list, max_length=5)

    # Cross-service correlation
    related_spark_app_ids: list[str] = Field(default_factory=list)
    related_hdfs_block_ids: list[str] = Field(default_factory=list)

    # Meta (filled bởi worker, không phải LLM)
    generated_at: datetime | None = None
    model: str | None = None
    tool_call_count: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None
    cluster: str = "kv-dwh-prod"
    env: str = "prod"


# =============================================================================
# Result event — đẩy ra Redis stream `rca:results` cho Story 3
# =============================================================================

class RCAResultEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    rca_id: str
    dag_id: str
    task_id: str
    run_id: str
    severity: Severity
    root_cause_category: RootCauseCategory
    confidence: float
    summary: str
    es_document_id: str   # để Story 3 link về Kibana
    generated_at: datetime
