"""Tools mà RCA agent (LLM) được phép gọi.

Mỗi tool có:
  1. Definition (OpenAI function-calling JSON schema) — `TOOL_DEFINITIONS`
  2. Implementation Python — class `RCAToolbox`
  3. Validation argument qua pydantic ngay khi LLM gửi (kẹp safety rails)

Quy ước cost control:
  - search_logs cap `size <= 100` ngay cả khi LLM xin nhiều hơn.
  - Time range mặc định ±15 phút quanh failure nếu LLM không nêu.
  - Mọi tool đều idempotent + read-only.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from elasticsearch import Elasticsearch
from pydantic import BaseModel, Field, ValidationError

from rca.config import settings
from rca.schema import LogHit, RCATask

logger = logging.getLogger(__name__)


# =============================================================================
# Tool argument schemas
# =============================================================================

class SearchLogsArgs(BaseModel):
    service_type: str = Field(..., description="airflow|spark|hdfs")
    query: str = Field(..., description="ES query_string syntax. Vd 'log.level:ERROR AND OutOfMemory'")
    from_time: datetime | None = None
    to_time: datetime | None = None
    size: int = Field(50, ge=1, le=100)
    sort_desc: bool = True


class GetDagRunHistoryArgs(BaseModel):
    dag_id: str
    task_id: str | None = None
    n_runs: int = Field(10, ge=1, le=50)


class GetSparkAppLogsArgs(BaseModel):
    spark_app_id: str
    log_level_min: str = Field("WARN", description="DEBUG|INFO|WARN|ERROR")
    size: int = Field(50, ge=1, le=100)


class GetHdfsBlockEventsArgs(BaseModel):
    block_id: str
    size: int = Field(20, ge=1, le=50)


# =============================================================================
# OpenAI function-calling definitions
# =============================================================================

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_logs",
            "description": (
                "Search log Airflow/Spark/HDFS đã ingest vào Elasticsearch. "
                "Trả về danh sách hit kèm timestamp, service, host, message. "
                "Dùng khi cần tìm error message cụ thể, hoặc xác nhận một event xảy ra."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_type": {"type": "string", "enum": ["airflow", "spark", "hdfs"]},
                    "query": {"type": "string"},
                    "from_time": {"type": "string", "format": "date-time"},
                    "to_time": {"type": "string", "format": "date-time"},
                    "size": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
                    "sort_desc": {"type": "boolean", "default": True},
                },
                "required": ["service_type", "query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_dag_run_history",
            "description": (
                "Xem N run gần nhất của 1 DAG (hoặc 1 task trong DAG). "
                "Dùng để biết task fail lần đầu hay là pattern lặp lại."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "dag_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "n_runs": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                },
                "required": ["dag_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_spark_app_logs",
            "description": (
                "Lấy log Spark driver+executor của 1 application_id. "
                "Tự động filter theo log_level_min. Dùng khi Airflow task chạy SparkSubmit."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "spark_app_id": {"type": "string", "description": "application_*"},
                    "log_level_min": {"type": "string", "enum": ["DEBUG", "INFO", "WARN", "ERROR"]},
                    "size": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
                },
                "required": ["spark_app_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_hdfs_block_events",
            "description": (
                "Tra event quanh 1 HDFS block_id (BLOCK_RECEIVED/REPLICATION/DELETE...). "
                "Hữu ích khi nghi ngờ data lost/replication issue."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "block_id": {"type": "string", "description": "blk_<id>_<gen>"},
                    "size": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                },
                "required": ["block_id"],
                "additionalProperties": False,
            },
        },
    },
]


# =============================================================================
# Toolbox implementation
# =============================================================================

_LEVEL_ORDER = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40, "FATAL": 50}


class RCAToolbox:
    """Mỗi RCA task tạo 1 toolbox vì state phụ thuộc context (failure window)."""

    def __init__(self, es_client: Elasticsearch, task: RCATask) -> None:
        self.es = es_client
        self.task = task
        # Mặc định window ±15 phút quanh failure (LLM có thể override)
        self._default_from = task.occurred_at - timedelta(minutes=15)
        self._default_to = task.occurred_at + timedelta(minutes=5)

    # ---- Public dispatch --------------------------------------------------

    def call(self, name: str, raw_args: str | dict[str, Any]) -> str:
        """Gọi 1 tool theo tên. Trả về JSON string để feed lại vào LLM.

        Nuốt mọi exception và trả về `{"error": "..."}` để LLM còn xử lý tiếp,
        không tự ý raise lên agent loop.
        """
        try:
            args_dict = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except json.JSONDecodeError as e:
            return json.dumps({"error": f"invalid_json_args: {e}"})

        try:
            if name == "search_logs":
                args = SearchLogsArgs(**args_dict)
                result = self.search_logs(args)
            elif name == "get_dag_run_history":
                args = GetDagRunHistoryArgs(**args_dict)
                result = self.get_dag_run_history(args)
            elif name == "get_spark_app_logs":
                args = GetSparkAppLogsArgs(**args_dict)
                result = self.get_spark_app_logs(args)
            elif name == "get_hdfs_block_events":
                args = GetHdfsBlockEventsArgs(**args_dict)
                result = self.get_hdfs_block_events(args)
            else:
                return json.dumps({"error": f"unknown_tool: {name}"})
        except ValidationError as e:
            return json.dumps({"error": "invalid_args", "details": e.errors()})
        except Exception as e:  # noqa: BLE001
            logger.exception("Tool %s raised", name)
            return json.dumps({"error": "tool_exception", "message": str(e)[:500]})

        return json.dumps(result, default=str)

    # ---- Implementations --------------------------------------------------

    def search_logs(self, args: SearchLogsArgs) -> dict[str, Any]:
        from_time = args.from_time or self._default_from
        to_time = args.to_time or self._default_to
        index_pattern = f"logs-{args.service_type}-*"

        body = {
            "size": args.size,
            "sort": [{"@timestamp": "desc" if args.sort_desc else "asc"}],
            "query": {
                "bool": {
                    "filter": [
                        {"range": {"@timestamp": {"gte": from_time.isoformat(),
                                                  "lte": to_time.isoformat()}}},
                        {"query_string": {"query": args.query, "default_operator": "AND"}},
                    ]
                }
            },
            "_source": [
                "@timestamp", "service.*", "host.*", "log.*", "message",
                "airflow.*", "spark.*", "hdfs.*",
            ],
        }
        resp = self.es.search(index=index_pattern, body=body)
        hits = [self._format_hit(h) for h in resp["hits"]["hits"]]
        return {
            "tool": "search_logs",
            "index_pattern": index_pattern,
            "from_time": from_time.isoformat(),
            "to_time": to_time.isoformat(),
            "total": resp["hits"]["total"]["value"],
            "returned": len(hits),
            "hits": [h.model_dump(mode="json") for h in hits],
        }

    def get_dag_run_history(self, args: GetDagRunHistoryArgs) -> dict[str, Any]:
        # Không dùng Airflow API, mà dùng task log vì đã ingest vào ES (đỡ thêm dependency).
        # Group theo run_id, lấy log line cuối cùng có level WARN/ERROR.
        body = {
            "size": 0,
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"airflow.dag_id": args.dag_id}},
                        *([{"term": {"airflow.task_id": args.task_id}}] if args.task_id else []),
                    ]
                }
            },
            "aggs": {
                "by_run": {
                    "terms": {"field": "airflow.run_id", "size": args.n_runs,
                              "order": {"latest": "desc"}},
                    "aggs": {
                        "latest": {"max": {"field": "@timestamp"}},
                        "had_error": {
                            "filter": {"terms": {"log.level": ["ERROR", "FATAL"]}}
                        },
                    },
                }
            },
        }
        resp = self.es.search(index="logs-airflow-*", body=body)
        buckets = resp["aggregations"]["by_run"]["buckets"]
        runs = [
            {
                "run_id": b["key"],
                "latest_log_at": b["latest"]["value_as_string"],
                "had_error": b["had_error"]["doc_count"] > 0,
                "log_count": b["doc_count"],
            }
            for b in buckets
        ]
        return {
            "tool": "get_dag_run_history",
            "dag_id": args.dag_id,
            "task_id": args.task_id,
            "n_runs": len(runs),
            "runs": runs,
        }

    def get_spark_app_logs(self, args: GetSparkAppLogsArgs) -> dict[str, Any]:
        min_lvl = _LEVEL_ORDER.get(args.log_level_min.upper(), 30)
        allowed = [lvl for lvl, v in _LEVEL_ORDER.items() if v >= min_lvl]

        body = {
            "size": args.size,
            "sort": [{"@timestamp": "desc"}],
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"spark.app_id": args.spark_app_id}},
                        {"terms": {"log.level": allowed}},
                    ]
                }
            },
            "_source": ["@timestamp", "service.*", "log.*", "message", "spark.*"],
        }
        resp = self.es.search(index="logs-spark-*", body=body)
        hits = [self._format_hit(h) for h in resp["hits"]["hits"]]
        return {
            "tool": "get_spark_app_logs",
            "spark_app_id": args.spark_app_id,
            "log_level_min": args.log_level_min,
            "total": resp["hits"]["total"]["value"],
            "returned": len(hits),
            "hits": [h.model_dump(mode="json") for h in hits],
        }

    def get_hdfs_block_events(self, args: GetHdfsBlockEventsArgs) -> dict[str, Any]:
        body = {
            "size": args.size,
            "sort": [{"@timestamp": "desc"}],
            "query": {"term": {"hdfs.block_id": args.block_id}},
            "_source": ["@timestamp", "service.*", "host.*", "log.*", "message", "hdfs.*"],
        }
        resp = self.es.search(index="logs-hdfs-*", body=body)
        hits = [self._format_hit(h) for h in resp["hits"]["hits"]]
        return {
            "tool": "get_hdfs_block_events",
            "block_id": args.block_id,
            "total": resp["hits"]["total"]["value"],
            "returned": len(hits),
            "hits": [h.model_dump(mode="json") for h in hits],
        }

    # ---- Helpers ----------------------------------------------------------

    @staticmethod
    def _format_hit(hit: dict[str, Any]) -> LogHit:
        src = hit["_source"]
        return LogHit(
            timestamp=src["@timestamp"],
            service_type=(src.get("service") or {}).get("type", "unknown"),
            service_node=(src.get("service") or {}).get("node", "unknown"),
            host=(src.get("host") or {}).get("name", "unknown"),
            log_level=(src.get("log") or {}).get("level", "INFO"),
            logger=(src.get("log") or {}).get("logger"),
            message=src.get("message", "")[:1500],  # cap để giảm token
            extra={
                k: src[k] for k in ("airflow", "spark", "hdfs") if k in src
            },
        )


def utc_now() -> datetime:
    return datetime.now(tz=timezone.utc)


__all__ = ["TOOL_DEFINITIONS", "RCAToolbox"]
