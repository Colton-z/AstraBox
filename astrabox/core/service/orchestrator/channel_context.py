"""Render the channel's frozen, not-yet-submitted conversation context."""

from __future__ import annotations

from typing import Any


def channel_turn_content(content: str, context: list[dict[str, Any]]) -> str:
    if not context:
        return content
    rows = ["以下是 Bot 未参与期间、当前会话中的群聊记录（按时间顺序）："]
    for message in context:
        recall = message.get("recall")
        text = (
            f"[该消息已于 {recall['timestamp']} 被撤回]"
            if isinstance(recall, dict)
            else str(message["content"])
        )
        rows.append(
            f"- [{message['timestamp']}] {message['participant']}：{text}"
        )
    rows.extend(("", "当前唤起 Bot 的消息：", content))
    return "\n".join(rows)


def channel_agent_decided_content(
    content: str,
    *,
    context: list[dict[str, Any]],
    participant: str,
    timestamp: str,
    instruction: str = "",
) -> str:
    """Wrap an unmentioned proactive message for main-agent verification and explicit opt-in reply."""
    body = channel_turn_content(content, context) if context else content
    parts = [
        "<channel_message "
        'mode="agent_decided" '
        'explicit_attention="false" '
        f'participant="{participant or "unknown"}" '
        f'timestamp="{timestamp or ""}">',
        body,
        "</channel_message>",
        "",
        "说明：这是主动监听模式下收到的一条未 @ 你的群消息。你当前的普通回复文本不会直接发送到群聊，只会在本会话中作为内部查证记录。",
        "请先使用工作区文件、Artifact 或 MCP 工具查证相关信息，并可按需静默执行后台更新；",
        "只有当你确认群聊确实需要你的发言时，再调用 reply_to_channel 工具向群聊发送回复；如果无需打扰群聊或仅需后台静默更新，请不要调用 reply_to_channel，直接结束本轮即可。",
    ]
    cleaned_instruction = instruction.strip()
    if cleaned_instruction:
        parts.append(f"附加判定说明：{cleaned_instruction}")
    return "\n".join(parts)
