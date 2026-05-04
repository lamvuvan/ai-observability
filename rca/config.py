"""Centralized config — đọc từ env vars, validate qua pydantic-settings.

Tất cả module RCA phải import `settings` từ đây thay vì `os.environ`.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RCA_", env_file=".env", extra="ignore")

    # --- LLM ---------------------------------------------------------------
    openai_api_key: str = Field(..., description="OPENAI_API_KEY", alias="OPENAI_API_KEY")
    openai_model: str = "gpt-4o-2024-08-06"  # Hỗ trợ structured outputs
    openai_max_tool_turns: int = 5            # Giới hạn vòng tool-call để tránh runaway cost
    openai_temperature: float = 0.1           # RCA cần ổn định, không sáng tạo
    openai_timeout_s: float = 60.0

    # --- Redis Streams (queue) --------------------------------------------
    redis_url: str = "redis://redis-1.kv-dwh-prod:6379/0"
    redis_stream_tasks: str = "rca:tasks"
    redis_stream_results: str = "rca:results"
    redis_consumer_group: str = "rca-workers"
    redis_consumer_name: str = "rca-worker-1"
    redis_block_ms: int = 5_000
    redis_max_pending_minutes: int = 10       # Reclaim message stuck > 10 phút

    # --- Elasticsearch ----------------------------------------------------
    es_hosts: list[str] = Field(default_factory=lambda: ["https://es-node-1:9200"])
    es_username: str = "rca_agent"
    es_password: str = Field(..., alias="ES_PASSWORD")
    es_verify_certs: bool = True
    es_request_timeout_s: float = 30.0

    # Indices/data streams
    es_logs_pattern: str = "logs-*"           # Cho tool search_logs
    es_rca_reports_index: str = "rca-reports"  # Data stream

    # --- Behavior ---------------------------------------------------------
    log_lines_initial: int = 200              # Số dòng cuối task log đưa vào prompt ban đầu
    log_lines_per_query: int = 100            # Cap mỗi tool call search_logs
    cluster_label: str = "kv-dwh-prod"        # Đính vào RCA report.labels.cluster
    env_label: str = "prod"

    # --- Validation -------------------------------------------------------
    eval_dataset_path: str = "tests/fixtures/rca_eval_dataset.jsonl"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
