"""OpenAI client wrapper cho RCA agent.

Strategy:
  1. Vòng tool-use: gọi `chat.completions.create` với tools=auto, no response_format.
     LLM hoặc trả `tool_calls` (loop tiếp) hoặc trả final text reasoning.
  2. Khi LLM dừng gọi tool (hoặc chạm `max_tool_turns`), gọi 1 lần cuối
     `beta.chat.completions.parse` với `response_format=RCAReport` để ép structured output.

Lý do tách 2 phase:
  - OpenAI structured outputs + tool calling chung có thể conflict (LLM phân vân
    giữa output JSON và tool_call). Tách riêng → đơn giản, predictable, dễ debug.
  - Final-call ép schema qua pydantic native → token tiết kiệm, parse 1 lần ăn ngay.

Retries: dùng tenacity cho transient (rate_limit, timeout). Giới hạn 3 lần.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import openai
from openai import OpenAI
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from rca.config import settings
from rca.schema import RCAReport
from rca.tools import TOOL_DEFINITIONS, RCAToolbox

logger = logging.getLogger(__name__)


_RETRYABLE = (
    openai.RateLimitError,
    openai.APITimeoutError,
    openai.APIConnectionError,
    openai.InternalServerError,
)


class LLMUsage:
    __slots__ = ("prompt_tokens", "completion_tokens", "tool_call_count")

    def __init__(self) -> None:
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.tool_call_count = 0

    def add(self, completion: ChatCompletion) -> None:
        if completion.usage:
            self.prompt_tokens += completion.usage.prompt_tokens
            self.completion_tokens += completion.usage.completion_tokens


class RCALLMClient:
    """Stateless wrapper. Mỗi RCA task gọi `run()` 1 lần."""

    def __init__(self, client: OpenAI | None = None) -> None:
        self._client = client or OpenAI(
            api_key=settings.openai_api_key,
            timeout=settings.openai_timeout_s,
        )

    def run(
        self,
        system_prompt: str,
        user_prompt: str,
        toolbox: RCAToolbox,
    ) -> tuple[RCAReport, LLMUsage, int]:
        """Trả về (report, usage, latency_ms)."""
        t0 = time.perf_counter()
        usage = LLMUsage()

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        # ----- Phase 1: tool-use loop --------------------------------------
        for turn in range(settings.openai_max_tool_turns):
            completion = self._chat(messages=messages, with_tools=True)
            usage.add(completion)
            assistant_msg = completion.choices[0].message

            if not assistant_msg.tool_calls:
                # LLM đã dừng tự nguyện — thêm reasoning vào messages, sang phase 2
                messages.append(_assistant_to_dict(assistant_msg))
                logger.debug("LLM stopped calling tools after %d turns", turn)
                break

            messages.append(_assistant_to_dict(assistant_msg))
            for tc in assistant_msg.tool_calls:
                usage.tool_call_count += 1
                logger.info(
                    "tool_call turn=%d name=%s args=%s",
                    turn, tc.function.name, tc.function.arguments[:200],
                )
                tool_result = toolbox.call(tc.function.name, tc.function.arguments)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": tool_result,
                })
        else:
            # Hết turn quota
            logger.warning(
                "Hit max_tool_turns=%d, forcing final answer",
                settings.openai_max_tool_turns,
            )
            messages.append({
                "role": "user",
                "content": (
                    "You have reached the maximum tool-call budget. "
                    "Produce the final RCA report now using the evidence already gathered."
                ),
            })

        # ----- Phase 2: structured output ----------------------------------
        report = self._final_structured(messages)

        latency_ms = int((time.perf_counter() - t0) * 1000)
        return report, usage, latency_ms

    # ---- internals --------------------------------------------------------

    @retry(
        retry=retry_if_exception_type(_RETRYABLE),
        wait=wait_exponential(multiplier=1, min=2, max=20),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def _chat(self, messages: list[dict[str, Any]], with_tools: bool) -> ChatCompletion:
        kwargs: dict[str, Any] = {
            "model": settings.openai_model,
            "messages": messages,
            "temperature": settings.openai_temperature,
        }
        if with_tools:
            kwargs["tools"] = TOOL_DEFINITIONS
            kwargs["tool_choice"] = "auto"
        return self._client.chat.completions.create(**kwargs)

    @retry(
        retry=retry_if_exception_type(_RETRYABLE),
        wait=wait_exponential(multiplier=1, min=2, max=20),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def _final_structured(self, messages: list[dict[str, Any]]) -> RCAReport:
        # Gắn 1 system nhắc cuối: chỉ produce JSON đúng schema, không gọi tool nữa
        final_messages = messages + [
            {
                "role": "user",
                "content": (
                    "Now produce the final RCA report. Respond with a single JSON object "
                    "matching the RCAReport schema. Do NOT call any tool."
                ),
            }
        ]
        completion = self._client.beta.chat.completions.parse(
            model=settings.openai_model,
            messages=final_messages,
            response_format=RCAReport,
            temperature=settings.openai_temperature,
        )
        msg = completion.choices[0].message
        if msg.refusal:
            raise RuntimeError(f"LLM refused to produce RCA: {msg.refusal}")
        if msg.parsed is None:
            # Fallback: parse từ raw content
            return RCAReport.model_validate_json(msg.content or "{}")
        return msg.parsed


def _assistant_to_dict(msg: ChatCompletionMessage) -> dict[str, Any]:
    """Convert OpenAI message object → dict để re-feed vào messages history."""
    out: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
    if msg.tool_calls:
        out["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                },
            }
            for tc in msg.tool_calls
        ]
    return out


def safe_json_dump(obj: Any) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)
