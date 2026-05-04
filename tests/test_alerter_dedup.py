"""Test dedup — Redis lock + ES state continuation."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import fakeredis
import pytest
from elasticsearch import NotFoundError

from alerter.dedup import Dedup
from alerter.schema import AlertState, Severity


@pytest.fixture()
def fake_dedup():
    r = fakeredis.FakeRedis(decode_responses=True)
    es = MagicMock()
    return Dedup(redis_client=r, es_client=es), r, es


def test_acquire_window_first_time_returns_true(fake_dedup):
    d, _, _ = fake_dedup
    assert d.acquire_window("k1", ttl=60) is True


def test_acquire_window_second_time_returns_false(fake_dedup):
    d, _, _ = fake_dedup
    d.acquire_window("k1", ttl=60)
    assert d.acquire_window("k1", ttl=60) is False  # in cooldown


def test_reset_window_releases_lock(fake_dedup):
    d, _, _ = fake_dedup
    d.acquire_window("k1", ttl=60)
    d.reset_window("k1")
    assert d.acquire_window("k1", ttl=60) is True


def test_get_state_returns_none_when_not_found(fake_dedup):
    d, _, es = fake_dedup
    es.get.side_effect = NotFoundError("nf", meta=None, body={})
    assert d.get_state("kx") is None


def test_get_state_parses_existing_doc(fake_dedup):
    d, _, es = fake_dedup
    now = datetime.now(tz=timezone.utc)
    es.get.return_value = {
        "_source": {
            "dedup_key": "k", "first_fired_at": now.isoformat(), "last_fired_at": now.isoformat(),
            "fire_count": 3, "last_severity": "HIGH", "state": "OPEN",
            "slack_thread_ts": "1.2", "jira_issue_key": "DATA-1", "last_alert_id": "a",
            "cluster": "kv-dwh-prod", "env": "prod",
        }
    }
    s = d.get_state("k")
    assert s is not None
    assert s.fire_count == 3
    assert s.jira_issue_key == "DATA-1"


def test_upsert_first_fire_sets_count_1(fake_dedup):
    d, _, es = fake_dedup
    es.get.side_effect = NotFoundError("nf", meta=None, body={})
    state = d.upsert_state("k", Severity.HIGH, last_alert_id="a1",
                           slack_thread_ts="ts1", jira_issue_key="DATA-9")
    assert state.fire_count == 1
    assert state.first_fired_at == state.last_fired_at
    assert state.jira_issue_key == "DATA-9"
    es.index.assert_called_once()


def test_upsert_subsequent_fire_increments_count_and_keeps_existing_refs(fake_dedup):
    d, _, es = fake_dedup
    now = datetime.now(tz=timezone.utc)
    es.get.return_value = {
        "_source": {
            "dedup_key": "k",
            "first_fired_at": now.isoformat(),
            "last_fired_at": now.isoformat(),
            "fire_count": 2, "last_severity": "HIGH", "state": "OPEN",
            "slack_thread_ts": "ts-old", "jira_issue_key": "DATA-OLD", "last_alert_id": "x",
            "cluster": "kv-dwh-prod", "env": "prod",
        }
    }
    state = d.upsert_state("k", Severity.HIGH, last_alert_id="a2",
                           slack_thread_ts=None, jira_issue_key=None)
    assert state.fire_count == 3
    # Existing refs preserved khi caller pass None (continuation case)
    assert state.jira_issue_key == "DATA-OLD"
    assert state.slack_thread_ts == "ts-old"
    assert state.last_alert_id == "a2"
