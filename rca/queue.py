"""Redis Streams wrapper — queue cho RCA pipeline.

Lý do chọn Streams thay vì RQ/Celery:
  - At-least-once + consumer groups native, không thêm broker layer.
  - `XPENDING`/`XCLAIM` cho phép reclaim message stuck (ví dụ worker crash giữa LLM call).
  - Không phụ thuộc framework, callback Airflow chỉ cần `redis-py` (xem extras `airflow`).

Cấu trúc message:
  field "payload" = JSON string của RCATask hoặc RCAResultEvent.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import redis
from pydantic import BaseModel

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StreamMessage:
    msg_id: str
    payload: dict[str, Any]


class RedisStreamQueue:
    """Producer + consumer wrapper cho 1 stream.

    Producer phía Airflow callback chỉ dùng `push()`. Worker dùng `consume()`
    (consumer group) + `ack()` + `reclaim_stale()`.
    """

    def __init__(
        self,
        redis_url: str,
        stream: str,
        consumer_group: str | None = None,
        consumer_name: str | None = None,
        max_pending_minutes: int = 10,
    ) -> None:
        self.client = redis.Redis.from_url(redis_url, decode_responses=True)
        self.stream = stream
        self.consumer_group = consumer_group
        self.consumer_name = consumer_name
        self.max_pending_ms = max_pending_minutes * 60 * 1000

    # ---- Producer side -----------------------------------------------------

    def push(self, model: BaseModel) -> str:
        """Push 1 pydantic model lên stream. Trả về msg_id Redis."""
        payload = model.model_dump_json()
        return self.client.xadd(self.stream, {"payload": payload})

    # ---- Consumer side -----------------------------------------------------

    def ensure_group(self) -> None:
        """Idempotent. Nếu stream chưa tồn tại, tạo luôn để XGROUP không lỗi."""
        if not self.consumer_group:
            raise RuntimeError("consumer_group required for consumer-side ops")
        try:
            self.client.xgroup_create(
                name=self.stream, groupname=self.consumer_group, id="0", mkstream=True
            )
            logger.info("Created consumer group %s on %s", self.consumer_group, self.stream)
        except redis.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise

    def consume(self, count: int = 1, block_ms: int = 5000) -> Iterator[StreamMessage]:
        """Yield message mới từ consumer group. Nếu trống, block tới `block_ms` rồi yield rỗng.

        Caller phải gọi ack() khi xử lý xong; nếu crash, reclaim_stale() sẽ pick lại.
        """
        if not (self.consumer_group and self.consumer_name):
            raise RuntimeError("consumer_group + consumer_name required")

        result = self.client.xreadgroup(
            groupname=self.consumer_group,
            consumername=self.consumer_name,
            streams={self.stream: ">"},
            count=count,
            block=block_ms,
        )
        if not result:
            return
        for _stream_name, entries in result:
            for msg_id, data in entries:
                try:
                    payload = json.loads(data["payload"])
                except (KeyError, json.JSONDecodeError) as e:
                    logger.exception("Bad message %s: %s", msg_id, e)
                    self.ack(msg_id)
                    continue
                yield StreamMessage(msg_id=msg_id, payload=payload)

    def ack(self, msg_id: str) -> None:
        if not self.consumer_group:
            return
        self.client.xack(self.stream, self.consumer_group, msg_id)

    def reclaim_stale(self, count: int = 10) -> Iterator[StreamMessage]:
        """Pick lại message pending quá `max_pending_ms` (worker chết giữa chừng).

        Dùng `XAUTOCLAIM` (Redis 6.2+).
        """
        if not (self.consumer_group and self.consumer_name):
            raise RuntimeError("consumer_group + consumer_name required")

        cursor = "0-0"
        next_cursor, messages, _deleted = self.client.xautoclaim(
            name=self.stream,
            groupname=self.consumer_group,
            consumername=self.consumer_name,
            min_idle_time=self.max_pending_ms,
            start_id=cursor,
            count=count,
        )
        for msg_id, data in messages:
            try:
                payload = json.loads(data["payload"])
            except Exception as e:  # noqa: BLE001
                logger.warning("Reclaimed unparseable msg %s, ack-discard: %s", msg_id, e)
                self.ack(msg_id)
                continue
            logger.warning("Reclaimed stale RCA task msg_id=%s", msg_id)
            yield StreamMessage(msg_id=msg_id, payload=payload)
        del next_cursor  # quiet linter

    # ---- Utility -----------------------------------------------------------

    def stream_length(self) -> int:
        return self.client.xlen(self.stream)


@contextmanager
def producer(redis_url: str, stream: str) -> Iterator[RedisStreamQueue]:
    """Context manager nhỏ cho callback site (đảm bảo close connection)."""
    q = RedisStreamQueue(redis_url=redis_url, stream=stream)
    try:
        yield q
    finally:
        try:
            q.client.close()
        except Exception:  # noqa: BLE001
            pass


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)
