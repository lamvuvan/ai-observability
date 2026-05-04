"""Schema invariants — bắt regression khi thay đổi RCAReport/RCATask."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from rca.schema import (
    Evidence,
    RCAReport,
    RCATask,
    RootCauseCategory,
    Severity,
    SuggestedAction,
)


def _now():
    return datetime.now(tz=timezone.utc)


def test_rca_task_minimal_valid():
    t = RCATask(
        task_id_correlation="abc",
        occurred_at=_now(),
        dag_id="d",
        task_id="t",
        run_id="r",
        try_number=1,
        hostname="h",
    )
    assert t.map_index == -1
    assert t.cluster == "kv-dwh-prod"


def test_rca_task_rejects_unknown_field():
    with pytest.raises(ValidationError):
        RCATask(
            task_id_correlation="abc",
            occurred_at=_now(),
            dag_id="d", task_id="t", run_id="r", try_number=1, hostname="h",
            wat="extra",  # type: ignore[call-arg]
        )


def test_rca_report_confidence_bounds():
    base = dict(
        rca_id="x", dag_id="d", task_id="t", run_id="r", try_number=1,
        occurred_at=_now(), summary="s",
        root_cause_category=RootCauseCategory.UNKNOWN,
        severity=Severity.LOW, is_transient=False,
    )
    with pytest.raises(ValidationError):
        RCAReport(**base, confidence=1.5)
    with pytest.raises(ValidationError):
        RCAReport(**base, confidence=-0.1)
    RCAReport(**base, confidence=0.5)  # ok


def test_rca_report_evidence_excerpt_capped():
    big = "x" * 2001
    with pytest.raises(ValidationError):
        Evidence(source="logs-airflow-worker", timestamp=_now(),
                 excerpt=big, why_relevant="r")


def test_suggested_action_title_capped():
    with pytest.raises(ValidationError):
        SuggestedAction(title="x" * 121, detail="d")


def test_root_cause_category_enum_stable():
    """Snapshot test - đổi enum sẽ break Story 4 dashboard."""
    expected = {
        "data_quality", "upstream_failure", "resource_exhaustion", "timeout",
        "permission", "code_bug", "config_error", "external_api", "network",
        "hdfs_issue", "spark_issue", "unknown",
    }
    assert {c.value for c in RootCauseCategory} == expected
