"""Explicit channel reply opt-in tool for agent-decided channel conversations.

When a channel binding runs under ``attention_policy = "agent_decided"``,
ordinary unmentioned messages enter the Session without opening a placeholder
reply in the channel. The main Agent inspects context, workspace files, or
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
                "Post a visible reply to the external messaging channel for the current "
                "message. For proactive unmentioned group messages (explicit_attention=\"false\"), "
                "your normal assistant text stays inside this session as internal notes and is NOT "
                "sent to the group. Verify workspace files, artifacts, or tools first; perform any "
                "background updates silently; call reply_to_channel ONLY when the group actually "
                "needs your response. To stay silent, omit calling reply_to_channel and end the turn."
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
    """Joined ``reply_to_channel`` text carried by ``channel_reply`` tool cards."""
    texts: list[str] = []
    for part in parts:
        data = part.get("data")
        if (
            part.get("type") == CARD_PART_TYPE
            and isinstance(data, Mapping)
            and data.get("kind") == CHANNEL_REPLY_CARD
        ):
            text = data.get("text")
            if isinstance(text, str) and text.strip():
                texts.append(text.strip())
    return "\n\n".join(texts) if texts else None
