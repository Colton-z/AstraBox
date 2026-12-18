"""Explicit channel reply opt-in tool for agent-decided channel conversations.

When a channel binding runs under ``attention_policy = "agent_decided"``,
group messages, mentions, console inputs and background continuations can
run without opening a placeholder. The main Agent inspects context, workspace files, or
artifacts first, optionally performs silent background updates, and invokes
``reply_to_channel`` only when it decides to speak in the channel.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from astrabox.core.service.artifacts.service import invalid
from astrabox.core.service.orchestrator.tool_cards import CARD_PART_TYPE

#: Tool card kind recorded by :func:`reply_to_channel` calls.
CHANNEL_REPLY_CARD = "channel_reply"
REPLY_TO_CHANNEL_TOOL = "reply_to_channel"

_TEXT_CHARS = 32000
_REASON_CHARS = 500


def channel_reply_tools() -> list[dict[str, Any]]:
    """The ``channel`` platform MCP server toolset."""
    return [
        {
            "name": REPLY_TO_CHANNEL_TOOL,
            "description": (
                "Send a visible reply to the channel. In agent-decided groups, ordinary text "
                "for group messages, @mentions, console inputs and background task completions "
                "stays in the session. Call once with the final "
                "reply in the text argument. Do not repeat a queued reply. "
                "Omit this tool when the group needs no reply."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "maxLength": _TEXT_CHARS,
                        "description": "The exact markdown/text message to deliver to the channel.",
                    },
                    "reason": {
                        "type": "string",
                        "maxLength": _REASON_CHARS,
                        "description": "Optional brief reason for sending this channel reply.",
                    },
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        }
    ]


def channel_reply_payload(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize a ``reply_to_channel`` call's arguments."""
    text = arguments.get("text")
    if not isinstance(text, str) or not text.strip():
        raise invalid("text must be a non-empty reply message")
    if len(text) > _TEXT_CHARS:
        raise invalid(f"text must be at most {_TEXT_CHARS} characters")
    payload: dict[str, Any] = {"text": text.strip()}
    if "reason" in arguments and arguments["reason"] is not None:
        reason = arguments["reason"]
        if not isinstance(reason, str):
            raise invalid("reason must be a string")
        cleaned = reason.strip()
        if len(cleaned) > _REASON_CHARS:
            raise invalid(f"reason must be at most {_REASON_CHARS} characters")
        if cleaned:
            payload["reason"] = cleaned
    return payload


def channel_reply_text_of(parts: Iterable[Mapping[str, Any]]) -> str | None:
    """Keep distinct replies in call order, even when the engine repeats a tool call."""
    texts: dict[str, None] = {}
    for part in parts:
        data = part.get("data")
        if (
            part.get("type") == CARD_PART_TYPE
            and isinstance(data, Mapping)
            and data.get("kind") == CHANNEL_REPLY_CARD
        ):
            text = data.get("text")
            if isinstance(text, str) and text.strip():
                texts[text.strip()] = None
    return "\n\n".join(texts) if texts else None
