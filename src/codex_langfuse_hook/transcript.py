"""Parse Codex's JSONL transcript into structured turns.

Codex writes one JSON object per line to:
  ~/.codex/sessions/YYYY/MM/DD/rollout-<SESSION_ID>.jsonl

Each line follows OpenAI's API message schema. We handle two shapes:

  Flat (message object directly):
    {"role": "user", "content": "...", ...}
    {"role": "assistant", "content": "...", "tool_calls": [...], "usage": {...}, ...}
    {"role": "tool", "tool_call_id": "...", "content": "..."}

  Wrapped (event envelope):
    {"type": "message", "data": {"role": "user", "content": "..."}}
    {"type": "usage", "data": {"prompt_tokens": 10, ...}}

A "turn" is one user message → one or more assistant messages →
zero or more tool messages. We accumulate them using the same
incremental-offset pattern as the Claude Code sibling package.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any, Optional

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Field accessors — handle both flat and wrapped shapes
# ---------------------------------------------------------------------------
def _unwrap(msg: dict) -> dict:
    """If the line is an event envelope, return the inner data dict."""
    if not isinstance(msg, dict):
        return {}
    if "data" in msg and isinstance(msg["data"], dict):
        return msg["data"]
    return msg


def get_role(msg: dict) -> Optional[str]:
    inner = _unwrap(msg)
    role = inner.get("role")
    if role in ("user", "assistant", "tool"):
        return role
    # Some Codex versions emit type="user_message" / type="assistant_message"
    t = msg.get("type") or ""
    if t in ("user_message", "user"):
        return "user"
    if t in ("assistant_message", "assistant"):
        return "assistant"
    if t == "tool_result":
        return "tool"
    return None


def get_content(msg: dict) -> Any:
    inner = _unwrap(msg)
    return inner.get("content")


def get_message_id(msg: dict) -> Optional[str]:
    inner = _unwrap(msg)
    mid = inner.get("id")
    if isinstance(mid, str) and mid:
        return mid
    return None


def get_model(msg: dict) -> str:
    inner = _unwrap(msg)
    return inner.get("model") or "codex"


def get_usage(msg: dict) -> dict:
    """Extract OpenAI-style usage from an assistant message.

    OpenAI returns:
      {"prompt_tokens": N, "completion_tokens": N, "total_tokens": N,
       "prompt_tokens_details": {"cached_tokens": N}}
    """
    inner = _unwrap(msg)
    return inner.get("usage") or {}


def get_tool_calls(msg: dict) -> list[dict]:
    inner = _unwrap(msg)
    calls = inner.get("tool_calls")
    if isinstance(calls, list):
        return calls
    return []


def get_tool_call_id(msg: dict) -> Optional[str]:
    inner = _unwrap(msg)
    tid = inner.get("tool_call_id")
    if isinstance(tid, str) and tid:
        return tid
    return None


def is_tool_message(msg: dict) -> bool:
    return get_role(msg) == "tool"


# ---------------------------------------------------------------------------
# Content helpers
# ---------------------------------------------------------------------------
def extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(item.get("text") or "")
                elif item.get("type") == "output_text":
                    parts.append(item.get("text") or "")
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p)
    return ""


# ---------------------------------------------------------------------------
# Truncation
# ---------------------------------------------------------------------------
def truncate_text(s: Optional[str], max_chars: int) -> tuple[str, dict]:
    if s is None:
        return "", {"truncated": False, "orig_len": 0}
    orig_len = len(s)
    if orig_len <= max_chars:
        return s, {"truncated": False, "orig_len": orig_len}
    head = s[:max_chars]
    return head, {
        "truncated": True,
        "orig_len": orig_len,
        "kept_len": len(head),
        "sha256": hashlib.sha256(s.encode("utf-8")).hexdigest(),
    }


def truncate_value(value: Any, max_chars: int) -> tuple[Any, Optional[dict]]:
    if isinstance(value, str):
        text, meta = truncate_text(value, max_chars)
        return text, (meta if meta.get("truncated") else None)
    if isinstance(value, (dict, list)):
        try:
            as_str = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return value, None
        if len(as_str) <= max_chars:
            return value, None
        text, meta = truncate_text(as_str, max_chars)
        return text, meta
    return value, None


# ---------------------------------------------------------------------------
# Turn assembly
# ---------------------------------------------------------------------------
@dataclass
class Turn:
    user_msg: dict
    assistant_msgs: list[dict]
    tool_results_by_id: dict[str, Any]


def split_for_commit(messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split messages into (committed, pending).

    We only commit a turn once we've seen at least one assistant message
    after the last real user message — otherwise the response may still
    be streaming and another hook fire will add to the same turn.
    """
    last_user = -1
    for i, m in enumerate(messages):
        if get_role(m) == "user" and not is_tool_message(m):
            last_user = i
    if last_user == -1:
        return [], list(messages)
    has_assistant = any(
        get_role(m) == "assistant" for m in messages[last_user:]
    )
    if has_assistant:
        return list(messages), []
    return list(messages[:last_user]), list(messages[last_user:])


def build_turns(messages: list[dict]) -> list[Turn]:
    """Group a flat list of transcript lines into Turns.

    Rules:
      - A user line (not a tool result) closes the previous turn and opens a new one.
      - tool lines are pinned to the current turn, keyed by tool_call_id, latest-wins.
      - Assistant lines are accumulated; multiple rows sharing the same id are deduped latest-wins.
    """
    turns: list[Turn] = []

    current_user: Optional[dict] = None
    assistant_order: list[str] = []
    assistant_latest: dict[str, dict] = {}
    tool_results_by_id: dict[str, Any] = {}

    def flush() -> None:
        nonlocal current_user
        if current_user is None or not assistant_latest:
            return
        ordered_assistants = [
            assistant_latest[mid]
            for mid in assistant_order
            if mid in assistant_latest
        ]
        turns.append(
            Turn(
                user_msg=current_user,
                assistant_msgs=ordered_assistants,
                tool_results_by_id=dict(tool_results_by_id),
            )
        )

    for msg in messages:
        role = get_role(msg)

        if is_tool_message(msg):
            tid = get_tool_call_id(msg)
            if tid:
                tool_results_by_id[tid] = get_content(msg)
            continue

        if role == "user":
            flush()
            current_user = msg
            assistant_order = []
            assistant_latest = {}
            tool_results_by_id = {}
            continue

        if role == "assistant":
            if current_user is None:
                continue
            mid = get_message_id(msg) or f"noid:{len(assistant_order)}"
            if mid not in assistant_latest:
                assistant_order.append(mid)
            assistant_latest[mid] = msg
            continue

    flush()
    return turns
