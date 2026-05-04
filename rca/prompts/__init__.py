"""Helper để load prompt files lazy + render template."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from rca.schema import RCATask

_PROMPT_DIR = Path(__file__).parent


@lru_cache(maxsize=4)
def _read(name: str) -> str:
    return (_PROMPT_DIR / name).read_text(encoding="utf-8")


def system_prompt() -> str:
    return _read("system.md")


def render_user_prompt(task: RCATask, recent_log_lines: list[dict[str, Any]]) -> str:
    template = _read("user_template.md")
    formatted_lines = "\n".join(_format_log_line(h) for h in recent_log_lines) or "(no log lines retrieved)"
    return template.format(
        rca_id=task.task_id_correlation,
        cluster=task.cluster,
        env=task.env,
        occurred_at=task.occurred_at.isoformat(),
        dag_id=task.dag_id,
        task_id=task.task_id,
        run_id=task.run_id,
        try_number=task.try_number,
        map_index=task.map_index,
        operator=task.operator or "unknown",
        hostname=task.hostname,
        log_url=task.log_url or "(none)",
        exception_class=task.exception_class or "(unknown)",
        exception_message=task.exception_message or "(no message)",
        exception_traceback=task.exception_traceback or "(no traceback captured)",
        log_lines_count=len(recent_log_lines),
        recent_log_lines=formatted_lines,
    )


def _format_log_line(hit: dict[str, Any]) -> str:
    ts = hit.get("timestamp")
    if isinstance(ts, datetime):
        ts = ts.isoformat()
    lvl = hit.get("log_level", "INFO")
    msg = hit.get("message", "").replace("\r", "")
    # 1 dòng/log để LLM dễ scan; multi-line message giữ nguyên (đã gom từ Filebeat)
    return f"[{ts}] {lvl} {msg}"


__all__ = ["system_prompt", "render_user_prompt"]
