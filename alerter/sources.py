"""Inbound source normalizers — convert RCA result event / proactive webhook → `Alert`.

Tách khỏi processor để dễ test (input dict → output Alert) và để thêm source mới
sau này (vd PagerDuty webhook) chỉ cần thêm 1 normalizer.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from alerter.config import settings
from alerter.schema import (
    Alert,
    AlertSource,
    ProactiveAlertIn,
)
from rca.schema import RCAResultEvent, RootCauseCategory


# =============================================================================
# RCA result event → Alert
# =============================================================================

def alert_from_rca(evt: RCAResultEvent, kibana_base_url: str | None = None) -> Alert:
    """Normalize RCAResultEvent (Story 2 emit) → canonical Alert."""
    dedup_key = (
        f"rca:dag={evt.dag_id}:task={evt.task_id}:cat={evt.root_cause_category.value}"
    )

    # Xây ES doc link tới Kibana — index là rca-reports
    es_doc_link = None
    if kibana_base_url:
        es_doc_link = (
            f"{kibana_base_url.rstrip('/')}/app/discover#/?_a=("
            f"index:'rca-reports*',query:(language:kuery,"
            f"query:'rca_id%20:%20%22{evt.rca_id}%22'))"
        )

    title = f"{evt.dag_id}.{evt.task_id} — {_humanize_category(evt.root_cause_category)}"
    summary = evt.summary

    return Alert(
        alert_id=str(uuid.uuid4()),
        dedup_key=dedup_key,
        source=AlertSource.RCA,
        fired_at=evt.generated_at,
        title=title,
        summary=summary,
        severity=evt.severity,
        dag_id=evt.dag_id,
        task_id=evt.task_id,
        run_id=evt.run_id,
        rca_id=evt.rca_id,
        rca_category=evt.root_cause_category,
        es_doc_link=es_doc_link,
        extra={"confidence": evt.confidence},
        cluster=settings.cluster_label,
        env=settings.env_label,
    )


def _humanize_category(c: RootCauseCategory) -> str:
    return {
        RootCauseCategory.DATA_QUALITY:        "Data quality issue",
        RootCauseCategory.UPSTREAM_FAILURE:    "Upstream failure",
        RootCauseCategory.RESOURCE_EXHAUSTION: "Resource exhaustion",
        RootCauseCategory.TIMEOUT:             "Timeout",
        RootCauseCategory.PERMISSION:          "Permission/access",
        RootCauseCategory.CODE_BUG:            "Code bug",
        RootCauseCategory.CONFIG_ERROR:        "Config error",
        RootCauseCategory.EXTERNAL_API:        "External API failure",
        RootCauseCategory.NETWORK:             "Network issue",
        RootCauseCategory.HDFS_ISSUE:          "HDFS issue",
        RootCauseCategory.SPARK_ISSUE:         "Spark issue",
        RootCauseCategory.UNKNOWN:             "Unknown root cause",
    }[c]


# =============================================================================
# Proactive webhook → Alert
# =============================================================================

def alert_from_proactive(p: ProactiveAlertIn) -> Alert:
    """Normalize Kibana rule webhook payload → canonical Alert."""
    dedup_key = f"proactive:{p.rule_name}:{p.grouping_key}"

    title = f"[Proactive] {p.rule_name}"
    summary = p.summary

    return Alert(
        alert_id=str(uuid.uuid4()),
        dedup_key=dedup_key,
        source=AlertSource.PROACTIVE,
        fired_at=p.fired_at or datetime.now(tz=timezone.utc),
        title=title,
        summary=summary,
        detail=p.detail,
        severity=p.severity,
        kibana_url=p.kibana_url,
        extra={
            "rule_id": p.rule_id,
            "metric_value": p.metric_value,
            "metric_threshold": p.metric_threshold,
            "grouping_key": p.grouping_key,
            **p.extra,
        },
        cluster=settings.cluster_label,
        env=settings.env_label,
    )
