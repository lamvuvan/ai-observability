"""Smoke test cho RedisStreamQueue — dùng fakeredis nếu có, skip nếu không."""

import pytest

pytest.importorskip("fakeredis")
import fakeredis  # noqa: E402

from rca.queue import RedisStreamQueue
from rca.schema import RCATask


@pytest.fixture()
def fake_queue(monkeypatch):
    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("rca.queue.redis.Redis.from_url", lambda *a, **kw: fake)
    q = RedisStreamQueue(
        redis_url="redis://stub", stream="t",
        consumer_group="g", consumer_name="c",
    )
    q.ensure_group()
    return q


def _task():
    from datetime import datetime, timezone
    return RCATask(
        task_id_correlation="abc", occurred_at=datetime.now(tz=timezone.utc),
        dag_id="d", task_id="t", run_id="r", try_number=1, hostname="h",
    )


def test_push_and_consume_roundtrip(fake_queue):
    msg_id = fake_queue.push(_task())
    assert msg_id

    msgs = list(fake_queue.consume(count=1, block_ms=100))
    assert len(msgs) == 1
    assert msgs[0].payload["task_id_correlation"] == "abc"
    fake_queue.ack(msgs[0].msg_id)


def test_consume_empty_yields_nothing(fake_queue):
    msgs = list(fake_queue.consume(count=1, block_ms=10))
    assert msgs == []


def test_ensure_group_idempotent(fake_queue):
    # Already created in fixture; calling again must not raise
    fake_queue.ensure_group()
    fake_queue.ensure_group()
