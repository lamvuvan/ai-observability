#!/usr/bin/env python3
"""Export Claude Code session transcript (JSONL) → Markdown.

Đọc 1 file `.jsonl` mà Claude Code lưu ở `~/.claude/projects/<project>/<sessionId>.jsonl`,
render thành Markdown đầy đủ:
  - User text (string hoặc tool_result blocks)
  - Assistant text + thinking blocks + tool_use calls

Truncate mỗi block > 2 KB → giữ 1500 ký tự đầu + 400 ký tự cuối, kèm note kích thước gốc.

Idempotent: chạy lại = overwrite output. Chỉ đọc input file (read-only).

Usage:
    python3 scripts/export_session.py \\
        --input  ~/.claude/projects/<proj>/<sessionId>.jsonl \\
        --output docs/session-export.md
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

# ----- Truncation rule (xem plan) -------------------------------------------
TRUNCATE_LIMIT = 2048
HEAD_KEEP = 1500
TAIL_KEEP = 400


def load_events(path: Path) -> Iterable[dict[str, Any]]:
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def truncate(s: str) -> str:
    if len(s) <= TRUNCATE_LIMIT:
        return s
    kb = len(s) // 1024
    return (
        s[:HEAD_KEEP]
        + f"\n\n…(truncated, original {kb} KB)\n\n"
        + s[-TAIL_KEEP:]
    )


def fence(content: str, lang: str = "") -> str:
    """Wrap content in markdown code fence. Auto-escape if content contains triple-backtick."""
    if "```" in content:
        # Tăng số backtick để tránh va chạm
        return f"````{lang}\n{content}\n````\n"
    return f"```{lang}\n{content}\n```\n"


def stringify_tool_result_content(content: Any) -> str:
    """Tool result content có thể là str hoặc list of {type:"text"|"image", ...}."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for blk in content:
            if not isinstance(blk, dict):
                parts.append(str(blk))
                continue
            t = blk.get("type")
            if t == "text":
                parts.append(blk.get("text", ""))
            elif t == "image":
                src = blk.get("source", {})
                media = src.get("media_type", "image")
                parts.append(f"[image: {media}]")
            else:
                parts.append(json.dumps(blk, ensure_ascii=False, indent=2))
        return "\n".join(parts)
    return json.dumps(content, ensure_ascii=False, indent=2)


def render_user(content: Any, out: list[str]) -> None:
    if isinstance(content, str):
        out.append(truncate(content) + "\n\n")
        return
    if not isinstance(content, list):
        out.append(fence(json.dumps(content, ensure_ascii=False, indent=2), "json"))
        return

    for blk in content:
        if not isinstance(blk, dict):
            continue
        t = blk.get("type")
        if t == "text":
            out.append(truncate(blk.get("text", "")) + "\n\n")
        elif t == "tool_result":
            tool_use_id = blk.get("tool_use_id", "?")
            is_error = blk.get("is_error", False)
            label = "❌ Tool error" if is_error else "📄 Tool result"
            out.append(f"#### {label} (id={tool_use_id})\n\n")
            text = stringify_tool_result_content(blk.get("content", ""))
            out.append(fence(truncate(text)))
        else:
            # Unknown block — dump JSON
            out.append(fence(json.dumps(blk, ensure_ascii=False, indent=2), "json"))


def render_assistant(content: Any, out: list[str]) -> None:
    if not isinstance(content, list):
        out.append(fence(json.dumps(content, ensure_ascii=False, indent=2), "json"))
        return

    for blk in content:
        if not isinstance(blk, dict):
            continue
        t = blk.get("type")
        if t == "thinking":
            text = (blk.get("thinking") or "").strip()
            if not text:
                # Claude Code redact extended-thinking khi lưu transcript;
                # giữ marker để user biết turn này có thinking
                out.append("##### 💭 Thinking _(redacted by Claude Code)_\n\n")
                continue
            out.append("##### 💭 Thinking\n\n")
            # Block quote để viewer collapse-able
            quoted = "\n".join(f"> {ln}" for ln in truncate(text).split("\n"))
            out.append(quoted + "\n\n")
        elif t == "text":
            text = blk.get("text", "")
            if text.strip():
                out.append(truncate(text) + "\n\n")
        elif t == "tool_use":
            name = blk.get("name", "?")
            tu_id = blk.get("id", "?")
            tu_input = blk.get("input", {})
            out.append(f"##### 🔧 Tool: `{name}` (id={tu_id})\n\n")
            out.append("**Input**:\n")
            input_json = json.dumps(tu_input, ensure_ascii=False, indent=2)
            out.append(fence(truncate(input_json), "json"))
        else:
            out.append(fence(json.dumps(blk, ensure_ascii=False, indent=2), "json"))


def render_attachment(event: dict[str, Any], out: list[str]) -> None:
    """Note 1 dòng cho attachment event."""
    ts = event.get("timestamp", "?")
    name = event.get("filename") or event.get("name") or "(unknown)"
    out.append(f"_📎 attachment at {ts}: {name}_\n\n")


def render(events: list[dict[str, Any]], session_id: str) -> str:
    out: list[str] = []
    out.append(f"# Chat session export — `{session_id}`\n\n")
    now = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    user_count = sum(1 for e in events if e.get("type") == "user")
    asst_count = sum(1 for e in events if e.get("type") == "assistant")
    out.append(
        f"*Exported {now} · {user_count} user message · {asst_count} assistant message · "
        f"truncate threshold {TRUNCATE_LIMIT} bytes*\n\n---\n\n"
    )

    turn = 0
    last_role: str | None = None
    for event in events:
        et = event.get("type")
        if et == "attachment":
            render_attachment(event, out)
            continue
        if et not in ("user", "assistant"):
            continue

        msg = event.get("message", {}) or {}
        role = msg.get("role") if isinstance(msg, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if role not in ("user", "assistant") or content is None:
            continue

        # Increment turn khi thấy user mới sau ít nhất 1 assistant
        if role == "user" and last_role == "assistant":
            turn += 1
            out.append("\n---\n\n")
        elif role == "user" and turn == 0:
            turn = 1

        ts = event.get("timestamp", "")
        ts_short = ts[:19] + "Z" if ts else ""

        if role == "user":
            out.append(f"## Turn {turn} · 🧑 User  \n*{ts_short}*\n\n")
            render_user(content, out)
        else:  # assistant
            out.append(f"## Turn {turn} · 🤖 Assistant  \n*{ts_short}*\n\n")
            render_assistant(content, out)

        last_role = role

    return "".join(out)


def detect_session_id(input_path: Path) -> str:
    """Lấy session ID từ tên file `<uuid>.jsonl`."""
    return input_path.stem


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--input", required=True, type=Path, help="Path tới session JSONL")
    ap.add_argument("--output", required=True, type=Path, help="Path file Markdown đầu ra")
    args = ap.parse_args()

    if not args.input.exists():
        print(f"ERROR: input not found: {args.input}", file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)

    events = list(load_events(args.input))
    if not events:
        print("ERROR: no events parsed from input", file=sys.stderr)
        return 1

    session_id = detect_session_id(args.input)
    md = render(events, session_id)
    args.output.write_text(md, encoding="utf-8")

    size = args.output.stat().st_size
    lines = md.count("\n")
    print(
        f"✓ Wrote {args.output} — {size:,} bytes, {lines:,} lines, "
        f"{len(events)} events processed",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
