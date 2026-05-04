"""Test Flask webhook — auth, schema validation, dispatch tới processor."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from alerter.config import settings
from alerter.schema import AlertAuditDoc, AlertSource, Channel, Severity
from alerter.webhook import create_app


@pytest.fixture()
def client_proc():
    proc = MagicMock()
    proc.handle.return_value = AlertAuditDoc(
        alert_id="a-1", dedup_key="proactive:r1:dag_id=x",
        source=AlertSource.PROACTIVE, severity=Severity.HIGH,
        title="t", summary="s",
        channels_attempted=[Channel.SLACK, Channel.JIRA],
        channels_succeeded=[Channel.SLACK, Channel.JIRA],
    )
    app = create_app(proc)
    app.config["TESTING"] = True
    return app.test_client(), proc


def _payload():
    return {
        "schema_version": 1,
        "rule_name": "DAG failure rate spike",
        "severity": "HIGH",
        "summary": "DAG etl_x had 7 errors in 30m",
        "grouping_key": "dag_id=etl_x",
        "fired_at": datetime.now(tz=timezone.utc).isoformat(),
        "metric_value": 7,
        "metric_threshold": 5,
    }


def test_healthz_no_auth(client_proc):
    client, _ = client_proc
    resp = client.get("/healthz")
    assert resp.status_code == 200


def test_proactive_missing_auth_401(client_proc):
    client, proc = client_proc
    resp = client.post("/webhook/proactive", json=_payload())
    assert resp.status_code == 401
    proc.handle.assert_not_called()


def test_proactive_wrong_token_401(client_proc):
    client, _ = client_proc
    resp = client.post("/webhook/proactive", json=_payload(),
                       headers={"Authorization": "Bearer wrong-token"})
    assert resp.status_code == 401


def test_proactive_invalid_payload_400(client_proc):
    client, _ = client_proc
    resp = client.post("/webhook/proactive", json={"missing": "fields"},
                       headers={"Authorization": f"Bearer {settings.webhook_token}"})
    assert resp.status_code == 400


def test_proactive_happy_path(client_proc):
    client, proc = client_proc
    resp = client.post("/webhook/proactive", json=_payload(),
                       headers={"Authorization": f"Bearer {settings.webhook_token}"})
    assert resp.status_code == 202
    body = resp.get_json()
    assert body["ok"] is True
    assert "alert_id" in body
    assert "channels_succeeded" in body
    proc.handle.assert_called_once()


def test_readyz_calls_es_and_redis_ping(client_proc):
    client, proc = client_proc
    proc.es.ping.return_value = True
    proc.dedup.r.ping.return_value = True
    resp = client.get("/readyz")
    assert resp.status_code == 200


def test_readyz_503_when_dependency_fails(client_proc):
    client, proc = client_proc
    proc.es.ping.side_effect = RuntimeError("es down")
    resp = client.get("/readyz")
    assert resp.status_code == 503
