"""Test source normalizers — RCA event → Alert, proactive webhook → Alert."""

from datetime import datetime, timezone

from alerter.schema import AlertSource, ProactiveAlertIn
from alerter.sources import alert_from_proactive, alert_from_rca
from rca.schema import RCAResultEvent, RootCauseCategory, Severity


def test_alert_from_rca_builds_dedup_key_with_category():
    evt = RCAResultEvent(
        rca_id="rca-1", dag_id="etl_x", task_id="load_y", run_id="r-1",
        severity=Severity.HIGH, root_cause_category=RootCauseCategory.RESOURCE_EXHAUSTION,
        confidence=0.85, summary="OOM",
        es_document_id="es-1", generated_at=datetime.now(tz=timezone.utc),
    )
    a = alert_from_rca(evt, kibana_base_url="https://kibana.test")
    assert a.source == AlertSource.RCA
    assert a.dedup_key == "rca:dag=etl_x:task=load_y:cat=resource_exhaustion"
    assert a.dag_id == "etl_x" and a.task_id == "load_y"
    assert "resource exhaustion" in a.title.lower()
    assert a.es_doc_link and "rca-1" in a.es_doc_link
    assert a.extra["confidence"] == 0.85


def test_alert_from_rca_no_kibana_url_when_base_missing():
    evt = RCAResultEvent(
        rca_id="rca-1", dag_id="x", task_id="y", run_id="z",
        severity=Severity.MEDIUM, root_cause_category=RootCauseCategory.NETWORK,
        confidence=0.5, summary="s", es_document_id="e", generated_at=datetime.now(tz=timezone.utc),
    )
    assert alert_from_rca(evt).es_doc_link is None


def test_alert_from_proactive_dedup_key_per_grouping():
    p = ProactiveAlertIn(
        rule_name="DAG failure rate spike",
        severity=Severity.HIGH,
        summary="DAG etl_x had 7 errors in 30m",
        grouping_key="dag_id=etl_x",
        fired_at=datetime.now(tz=timezone.utc),
        metric_value=7.0, metric_threshold=5.0,
    )
    a = alert_from_proactive(p)
    assert a.source == AlertSource.PROACTIVE
    assert a.dedup_key == "proactive:DAG failure rate spike:dag_id=etl_x"
    assert "Proactive" in a.title
    assert a.extra["metric_value"] == 7.0


def test_proactive_payload_rejects_unknown_field():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ProactiveAlertIn(
            rule_name="x", severity=Severity.LOW, summary="s",
            grouping_key="g", fired_at=datetime.now(tz=timezone.utc),
            wat="extra",  # type: ignore[call-arg]
        )
