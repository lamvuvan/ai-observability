"""Centralized config cho alerter — env vars `ALERTER_*` (+ shared `ES_*`).

Reuse `RCA_*` vars khi cần (Redis URL có thể chung) để khỏi định nghĩa lại trên
node deploy.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AlerterSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ALERTER_", env_file=".env", extra="ignore")

    # --- Redis (chia sẻ với RCA) -----------------------------------------
    redis_url: str = Field(default="redis://redis-1.kv-dwh-prod:6379/0", alias="RCA_REDIS_URL")
    redis_stream_results: str = Field(default="rca:results", alias="RCA_REDIS_STREAM_RESULTS")
    redis_consumer_group: str = "alerter-workers"
    redis_consumer_name: str = "alerter-1"
    redis_block_ms: int = 5_000

    # --- Dedup ------------------------------------------------------------
    dedup_cooldown_seconds: int = 3600  # 1h: cùng dedup_key trong cửa sổ này → comment thay vì tạo mới
    dedup_state_ttl_seconds: int = 86_400 * 7  # state OPEN giữ 7d (auto close nếu không có fire mới)

    # --- HTTP webhook -----------------------------------------------------
    http_host: str = "0.0.0.0"
    http_port: int = 8088
    webhook_token: str = Field(..., alias="ALERTER_WEBHOOK_TOKEN")  # Bearer token Kibana phải gửi

    # --- Slack ------------------------------------------------------------
    slack_webhook_url: str = Field(..., alias="ALERTER_SLACK_WEBHOOK_URL")
    slack_channel: str = "#data-alerts"  # chỉ để hiển thị trong message body, webhook đã gắn channel
    slack_mention_critical: str = "<!here>"  # mention khi CRITICAL
    slack_dry_run: bool = False

    # --- Jira -------------------------------------------------------------
    jira_base_url: str = Field(..., alias="ALERTER_JIRA_BASE_URL")  # https://kiotviet.atlassian.net
    jira_email: str = Field(..., alias="ALERTER_JIRA_EMAIL")
    jira_api_token: str = Field(..., alias="ALERTER_JIRA_API_TOKEN")
    jira_project_key: str = "DATA"
    jira_issue_type: str = "Bug"
    jira_default_assignee_account_id: str | None = None  # accountId, không phải email
    jira_dry_run: bool = False

    # --- Elasticsearch ----------------------------------------------------
    es_hosts: list[str] = Field(default_factory=lambda: ["https://es-node-1:9200"])
    es_username: str = "alerter_writer"
    es_password: str = Field(..., alias="ES_PASSWORD")
    es_verify_certs: bool = True
    es_request_timeout_s: float = 15.0
    es_alerts_index: str = "alerts-events"        # data stream (audit log)
    es_alerts_state_index: str = "alerts-state"   # regular index, _id = dedup_key

    # --- Routing thresholds (có thể tune) --------------------------------
    enable_low_severity_audit: bool = True  # LOW vẫn ghi vào alerts-* để truy vết, không gửi đi đâu

    # --- Misc -------------------------------------------------------------
    cluster_label: str = Field(default="kv-dwh-prod", alias="RCA_CLUSTER_LABEL")
    env_label: str = Field(default="prod", alias="RCA_ENV_LABEL")


@lru_cache(maxsize=1)
def get_settings() -> AlerterSettings:
    return AlerterSettings()  # type: ignore[call-arg]


settings = get_settings()
