"""Tests cho RCAToolbox — verify ES query body đúng + arg validation.

Không gọi ES thật; mock `Elasticsearch.search` để inspect query body.
"""

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from rca.schema import RCATask
from rca.tools import RCAToolbox


def _task():
    return RCATask(
        task_id_correlation="x", occurred_at=datetime(2026, 4, 21, 3, 15, tzinfo=timezone.utc),
        dag_id="d", task_id="t", run_id="r", try_number=1, hostname="h",
    )


def _es_with_search(hits=None, total=0, aggs=None):
    es = MagicMock()
    es.search.return_value = {
        "hits": {
            "total": {"value": total or len(hits or [])},
            "hits": [{"_source": h} for h in (hits or [])],
        },
        "aggregations": aggs or {},
    }
    return es


def test_search_logs_default_window_and_index():
    es = _es_with_search(hits=[
        {"@timestamp": "2026-04-21T03:14:00Z",
         "service": {"type": "airflow", "node": "worker"},
         "host": {"name": "h1"}, "log": {"level": "ERROR"}, "message": "oops",
         "airflow": {"dag_id": "d"}}
    ])
    box = RCAToolbox(es, _task())
    raw = box.call("search_logs", {"service_type": "airflow", "query": "log.level:ERROR"})
    out = json.loads(raw)

    assert out["index_pattern"] == "logs-airflow-*"
    assert out["returned"] == 1
    # Cap size mặc định 50
    body = es.search.call_args.kwargs["body"]
    assert body["size"] == 50
    # Window default ±15phút quanh occurred_at
    rng = body["query"]["bool"]["filter"][0]["range"]["@timestamp"]
    assert rng["gte"].startswith("2026-04-21T03:00:00")
    assert rng["lte"].startswith("2026-04-21T03:20:00")


def test_search_logs_caps_size_at_100():
    es = _es_with_search()
    box = RCAToolbox(es, _task())
    raw = box.call("search_logs", {"service_type": "spark", "query": "*", "size": 9999})
    out = json.loads(raw)
    # Pydantic ValidationError → "error":"invalid_args"
    assert out["error"] == "invalid_args"


def test_call_unknown_tool():
    es = _es_with_search()
    box = RCAToolbox(es, _task())
    out = json.loads(box.call("nuke_cluster", {}))
    assert "unknown_tool" in out["error"]


def test_invalid_json_args():
    es = _es_with_search()
    box = RCAToolbox(es, _task())
    out = json.loads(box.call("search_logs", "not-json"))
    assert "invalid_json_args" in out["error"]


def test_get_dag_run_history_aggregation():
    es = _es_with_search(aggs={
        "by_run": {
            "buckets": [
                {"key": "run-1", "doc_count": 100,
                 "latest": {"value_as_string": "2026-04-21T01:00:00Z"},
                 "had_error": {"doc_count": 3}},
                {"key": "run-2", "doc_count": 80,
                 "latest": {"value_as_string": "2026-04-20T01:00:00Z"},
                 "had_error": {"doc_count": 0}},
            ]
        }
    })
    box = RCAToolbox(es, _task())
    out = json.loads(box.call("get_dag_run_history", {"dag_id": "d", "task_id": "t", "n_runs": 5}))
    assert out["n_runs"] == 2
    assert out["runs"][0]["had_error"] is True
    assert out["runs"][1]["had_error"] is False


def test_get_spark_app_logs_filters_level():
    es = _es_with_search(hits=[{
        "@timestamp": "2026-04-21T03:14:00Z",
        "service": {"type": "spark", "node": "executor"},
        "host": {"name": "h"}, "log": {"level": "ERROR"}, "message": "OOM",
        "spark": {"app_id": "application_1"},
    }])
    box = RCAToolbox(es, _task())
    out = json.loads(box.call("get_spark_app_logs",
                              {"spark_app_id": "application_1", "log_level_min": "WARN"}))
    body = es.search.call_args.kwargs["body"]
    levels = body["query"]["bool"]["filter"][1]["terms"]["log.level"]
    assert "ERROR" in levels and "FATAL" in levels and "WARN" in levels
    assert "INFO" not in levels and "DEBUG" not in levels
    assert out["returned"] == 1


def test_tool_swallows_es_exception():
    es = MagicMock()
    es.search.side_effect = RuntimeError("ES down")
    box = RCAToolbox(es, _task())
    out = json.loads(box.call("search_logs", {"service_type": "hdfs", "query": "*"}))
    assert out["error"] == "tool_exception"
    assert "ES down" in out["message"]
