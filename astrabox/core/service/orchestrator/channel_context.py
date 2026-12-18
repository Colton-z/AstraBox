"""Render the channel's frozen, not-yet-submitted conversation context."""

from __future__ import annotations

import re
from typing import Any

from astrabox.common.utils.errors import APIError

MAX_CHANNEL_PROMPT_CHARS = 4000
CHANNEL_PROMPT_VARIABLES = (
    "message", "participant", "mention", "timestamp", "context",
)
DEFAULT_CHANNEL_PROMPT_TEMPLATE = """普通输出仅留在会话内。需要在群里发言时，调用 reply_to_channel。

{{context}}
群消息（{{participant}}，{{mention}}）
{{message}}"""
_VARIABLE = re.compile(r"\{\{([a-z_]+)\}\}")


def require_single_channel_prompt(prompt_prefix: Any, response_instruction: Any) -> None:
    """A group prompt must be one complete template with no implicit additions."""
    if str(prompt_prefix or "").strip() or str(response_instruction or "").strip():
        raise APIError(
            code="INVALID_REQUEST", status_code=400,
            message=(
                "agent_decided uses channel_prompt_template only. Move the group rules into it, "
                "include {{message}} once and clear prompt_prefix and response_instruction."
            ),
        )


def validate_channel_prompt_template(template: str) -> None:
    """Only named substitutions. Never evaluate expressions or reparse a value."""
    if len(template) > MAX_CHANNEL_PROMPT_CHARS:
        raise ValueError(f"must be at most {MAX_CHANNEL_PROMPT_CHARS} characters")
    variables = _VARIABLE.findall(template)
    unknown = set(variables).difference(CHANNEL_PROMPT_VARIABLES)
    if unknown or "{{" in _VARIABLE.sub("", template):
        raise ValueError(f"uses an invalid placeholder. Allowed variables are {', '.join(CHANNEL_PROMPT_VARIABLES)}")
    if variables.count("message") != 1:
        raise ValueError("must include {{message}} exactly once")
    if variables.count("context") > 1:
        raise ValueError("may include {{context}} at most once")


def _context_rows(context: list[dict[str, Any]]) -> list[str]:
    rows = []
    for message in context:
        recall = message.get("recall")
        text = (
            f"[该消息已于 {recall['timestamp']} 被撤回]"
            if isinstance(recall, dict)
            else str(message["content"])
        )
        rows.append(f"- [{message['timestamp']}] {message['participant']}：{text}")
    return rows


def channel_turn_content(content: str, context: list[dict[str, Any]]) -> str:
    if not context:
        return content
    return "\n".join((
        "以下是 Bot 未参与期间、当前会话中的群聊记录（按时间顺序）：",
        *_context_rows(context), "", "当前唤起 Bot 的消息：", content,
    ))


def channel_agent_decided_content(
    content: str,
    *,
    context: list[dict[str, Any]],
    participant: str,
    timestamp: str,
    mentioned: bool = False,
    template: str | None = None,
) -> str:
    """Render one group input. Delivery permissions are independent of its text."""
    values = {
        "message": content,
        "participant": participant or "未知成员",
        "mention": "已 @ 你" if mentioned else "未 @ 你",
        "timestamp": timestamp,
        "context": "\n".join(_context_rows(context)),
    }
    lines = []
    for line in (template or DEFAULT_CHANNEL_PROMPT_TEMPLATE).split("\n"):
        names = _VARIABLE.findall(line)
        # Hide the whole label when a line has only empty optional fields.
        if names and not any(values[name] for name in names):
            continue
        lines.append(_VARIABLE.sub(lambda match: values[match[1]], line))
    return "\n".join(lines)
