"""Test routing table — invariants quan trọng vì đây là contract với người vận hành."""

from datetime import datetime, timezone

import pytest

from alerter.config import settings
from alerter.router import route
from alerter.schema import Alert, AlertSource, Channel, Severity


def _alert(severity: Severity) -> Alert:
    return Alert(
        alert_id="a", dedup_key="k", source=AlertSource.RCA,
        fired_at=datetime.now(tz=timezone.utc),
        title="t", summary="s", severity=severity,
    )


def test_critical_routes_to_slack_and_jira_with_mention():
    d = route(_alert(Severity.CRITICAL))
    assert Channel.SLACK in d.channels
    assert Channel.JIRA in d.channels
    assert d.slack_mention == "<!here>"
    assert d.jira_priority == "Highest"
    assert d.skip_reason is None


def test_high_routes_to_slack_and_jira_no_mention():
    d = route(_alert(Severity.HIGH))
    assert d.channels == [Channel.SLACK, Channel.JIRA]
    assert d.slack_mention is None
    assert d.jira_priority == "High"


def test_medium_routes_to_slack_only():
    d = route(_alert(Severity.MEDIUM))
    assert d.channels == [Channel.SLACK]
    assert d.jira_priority is None


def test_low_audit_only_when_enabled():
    settings.enable_low_severity_audit = True
    d = route(_alert(Severity.LOW))
    assert d.channels == [Channel.AUDIT_ONLY]
    assert d.skip_reason and "audit_only" in d.skip_reason


def test_low_dropped_when_audit_disabled():
    original = settings.enable_low_severity_audit
    settings.enable_low_severity_audit = False
    try:
        d = route(_alert(Severity.LOW))
        assert d.channels == []
        assert d.skip_reason and "drop" in d.skip_reason
    finally:
        settings.enable_low_severity_audit = original


@pytest.mark.parametrize("sev,expect_pri", [
    (Severity.CRITICAL, "Highest"),
    (Severity.HIGH, "High"),
])
def test_jira_priority_mapping(sev, expect_pri):
    assert route(_alert(sev)).jira_priority == expect_pri


def test_slack_dry_run_strips_slack_channel():
    settings.slack_dry_run = True
    try:
        d = route(_alert(Severity.HIGH))
        assert Channel.SLACK not in d.channels
        assert Channel.AUDIT_ONLY in d.channels
        assert d.skip_reason and "slack_dry_run" in d.skip_reason
    finally:
        settings.slack_dry_run = False


def test_jira_dry_run_strips_jira_channel():
    settings.jira_dry_run = True
    try:
        d = route(_alert(Severity.CRITICAL))
        assert Channel.JIRA not in d.channels
        assert Channel.AUDIT_ONLY in d.channels
    finally:
        settings.jira_dry_run = False
