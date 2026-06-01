"""Langfuse dispatch — emit one trace per turn using the v3 SDK.

Schema we produce per turn:

  trace                (named "Codex - Turn N", session_id, user_id, tags)
    └─ root span       "Codex - Turn N"        (input = user text)
        ├─ generation  "Codex Response"         (model, input/output, token usage)
        └─ tool span   "Tool: <name>"           (input + output, one per call)

OpenAI token field mapping → Langfuse:
  prompt_tokens                      → input_tokens
  completion_tokens                  → output_tokens
  prompt_tokens_details.cached_tokens → cache_read_input_tokens
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .config import Config
from .transcript import (
    Turn,
    extract_text,
    get_content,
    get_model,
    get_tool_calls,
    get_usage,
    truncate_text,
    truncate_value,
)

log = logging.getLogger(__name__)


def _tool_calls_for_turn(turn: Turn, max_chars: int) -> list[dict]:
    calls: list[dict] = []
    seen_ids: set[str] = set()

    for am in turn.assistant_msgs:
        for tc in get_tool_calls(am):
            tid = str(tc.get("id") or "")
            if tid and tid in seen_ids:
                continue
            if tid:
                seen_ids.add(tid)

            fn = tc.get("function") or {}
            name = fn.get("name") or tc.get("name") or "unknown"

            # OpenAI serialises tool input as a JSON string in "arguments"
            raw_args = fn.get("arguments") or tc.get("input")
            if isinstance(raw_args, str):
                try:
                    tool_input: Any = json.loads(raw_args)
                except (json.JSONDecodeError, ValueError):
                    tool_input = raw_args
            else:
                tool_input = raw_args

            trunc_input, in_meta = truncate_value(tool_input, max_chars)

            raw_output = turn.tool_results_by_id.get(tid)
            if raw_output is None:
                trunc_output: Any = None
                out_meta = None
            elif isinstance(raw_output, str):
                trunc_output, out_meta = truncate_text(raw_output, max_chars)
                if not out_meta.get("truncated"):
                    out_meta = None
            else:
                try:
                    as_str = json.dumps(raw_output, ensure_ascii=False)
                except (TypeError, ValueError):
                    as_str = str(raw_output)
                if len(as_str) <= max_chars:
                    trunc_output, out_meta = raw_output, None
                else:
                    trunc_output, out_meta = truncate_text(as_str, max_chars)

            calls.append({
                "id": tid,
                "name": name,
                "input": trunc_input,
                "input_meta": in_meta,
                "output": trunc_output,
                "output_meta": out_meta,
            })
    return calls


def _sum_usage(assistant_msgs: list[dict]) -> dict:
    """Sum OpenAI usage across every assistant call in a turn.

    OpenAI fields:
      prompt_tokens, completion_tokens, total_tokens,
      prompt_tokens_details.cached_tokens
    """
    totals: dict[str, int] = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cached_tokens": 0,
    }
    seen_ids: set[str] = set()
    for am in assistant_msgs:
        from .transcript import _unwrap, get_message_id
        inner = _unwrap(am)
        mid = get_message_id(am)
        if isinstance(mid, str) and mid:
            if mid in seen_ids:
                continue
            seen_ids.add(mid)
        u = inner.get("usage") or {}
        for k in ("prompt_tokens", "completion_tokens"):
            try:
                totals[k] += int(u.get(k) or 0)
            except (TypeError, ValueError):
                pass
        details = u.get("prompt_tokens_details") or {}
        try:
            totals["cached_tokens"] += int(details.get("cached_tokens") or 0)
        except (TypeError, ValueError):
            pass
    return totals


def emit_turn(
    *,
    langfuse,
    cfg: Config,
    user_id: str,
    session_id: str,
    turn_num: int,
    turn: Turn,
    transcript_path: Path,
) -> None:
    from langfuse import propagate_attributes

    user_text_raw = extract_text(get_content(turn.user_msg))
    user_text, user_text_meta = truncate_text(user_text_raw, cfg.max_chars)

    last_assistant = turn.assistant_msgs[-1]
    assistant_text_raw = extract_text(get_content(last_assistant))
    assistant_text, assistant_text_meta = truncate_text(assistant_text_raw, cfg.max_chars)

    model = get_model(turn.assistant_msgs[0])
    usage = _sum_usage(turn.assistant_msgs)
    tool_calls = _tool_calls_for_turn(turn, cfg.max_chars)

    trace_name = f"Codex - Turn {turn_num}"
    user_local = user_id.split("@", 1)[0] if "@" in user_id else user_id
    tags = [
        f"project:{cfg.project_name}",
        f"user_project:{user_local}-{cfg.project_name}",
        f"model:{model}",
        "codex",
    ]

    prompt_tokens = _as_int(usage.get("prompt_tokens"))
    completion_tokens = _as_int(usage.get("completion_tokens"))
    cached_tokens = _as_int(usage.get("cached_tokens"))

    # Map to Langfuse's standard field names
    usage_details: dict[str, int] = {
        "input_tokens": prompt_tokens,
        "output_tokens": completion_tokens,
    }
    if cached_tokens:
        usage_details["cache_read_input_tokens"] = cached_tokens

    with propagate_attributes(
        session_id=session_id,
        user_id=user_id,
        trace_name=trace_name,
        tags=tags,
    ):
        with langfuse.start_as_current_observation(
            name=trace_name,
            input={"role": "user", "content": user_text},
            metadata={
                "source": "codex",
                "project": cfg.project_name,
                "session_id": session_id,
                "turn_number": turn_num,
                "transcript_path": str(transcript_path),
                "user_text": user_text_meta,
                "tool_call_count": len(tool_calls),
            },
        ) as trace_span:
            with langfuse.start_as_current_observation(
                name="Codex Response",
                as_type="generation",
                model=model,
                input={"role": "user", "content": user_text},
                output={"role": "assistant", "content": assistant_text},
                usage_details=usage_details,
                metadata={
                    "assistant_text": assistant_text_meta,
                    "tool_count": len(tool_calls),
                },
            ):
                pass

            for tc in tool_calls:
                with langfuse.start_as_current_observation(
                    name=f"Tool: {tc['name']}",
                    as_type="tool",
                    input=tc["input"],
                    metadata={
                        "tool_name": tc["name"],
                        "tool_id": tc["id"],
                        "input_meta": tc["input_meta"],
                        "output_meta": tc["output_meta"],
                    },
                ) as tool_obs:
                    tool_obs.update(output=tc["output"])

            trace_span.update(output={"role": "assistant", "content": assistant_text})

    log.info(
        "Emitted turn user=%s project=%s session=%s turn=%d tools=%d "
        "in=%d out=%d cached=%d",
        user_id,
        cfg.project_name,
        session_id,
        turn_num,
        len(tool_calls),
        prompt_tokens,
        completion_tokens,
        cached_tokens,
    )


def _as_int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0
