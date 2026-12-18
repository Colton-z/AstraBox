"""Tests for Claude-Tag-style ``attention_policy = "agent_decided"`` channel delivery."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.config.settings import get_settings
from astrabox.core.model import AgentView
from astrabox.core.service.orchestrator.agent_config_service import AgentConversationAdmission
from astrabox.core.service.orchestrator.channel_context import channel_agent_decided_content
from astrabox.core.service.orchestrator.channel_ingress_service import ChannelIngressService
from astrabox.core.service.orchestrator.channel_replies import reply_segments
from astrabox.core.service.orchestrator.channel_reply_tool import (
    CHANNEL_REPLY_CARD,
    REPLY_TO_CHANNEL_TOOL,
)
from astrabox.core.service.orchestrator.conversation_targets import (
    ConversationTarget,
    ConversationTargets,
)
from astrabox.core.service.orchestrator.deployment_schema import get_deployment_schema
from astrabox.core.service.orchestrator.deployment_service import DeploymentService
from astrabox.core.service.orchestrator.engine.frame_scope import mark_engine_public_ui_frame
from astrabox.core.service.orchestrator.platform_mcp_service import PlatformMCPService
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    CHANNEL_AGENT_DECIDED_SOURCE_TYPE,
    CHANNEL_PLATFORM_SERVER,
    binding_mcp_server_definitions,
    prepared_runtime_serves,
    runtime_mcp_servers_for_binding,
)
from astrabox.core.service.orchestrator.session_lifecycle.service import SessionLifecycleService
from astrabox.core.service.orchestrator.tool_cards import CARD_PART_TYPE
from astrabox.persistence.repository.channel_repository import (
    INBOUND_RECEIVED,
    OUTBOX_DEAD,
    OUTBOX_DELIVERED,
    OUTBOX_PENDING,
    OUTBOX_SENDING,
    _payload_columns,
)
from astrabox.seams.channel import (
    EVENT_SETTLED,
    EVENT_TURN_STARTED,
    ChannelAttention,
    ChannelDeliveryHandle,
    ChannelDeliveryReceipt,
    ChannelEvent,
    ChannelInbound,
    ChannelProvider,
    register_channel,
)


class _RecordingDeliveryHandle(ChannelDeliveryHandle):
    """Recording streaming handle emitting receipts on settlement."""

    def __init__(self, provider: "_AgentDecidedStreamingChannel", reply_context: dict[str, Any]) -> None:
        self._provider = provider
        self._reply_context = dict(reply_context)
        self.events: list[ChannelEvent] = []
        self.closed = False

    async def emit(self, event: ChannelEvent) -> ChannelDeliveryReceipt | None:
        self.events.append(event)
        self._provider.emitted_events.append((self._reply_context, event))
        if event.type == EVENT_SETTLED:
            return ChannelDeliveryReceipt(message_ids=["card-msg-1"])
        return None

    async def close(self) -> None:
        self.closed = True


class _AgentDecidedStreamingChannel(ChannelProvider):
    """Spec-conformant streaming provider: leaves base deliver_outbound as no-op."""

    name = "agent_decided_test"
    supports_streaming_delivery = True
    supports_interaction_actions = True

    def __init__(self) -> None:
        self.opened_streams: list[tuple[dict[str, Any], list[str]]] = []
        self.handles: list[_RecordingDeliveryHandle] = []
        self.emitted_events: list[tuple[dict[str, Any], ChannelEvent]] = []

    def verify_and_resolve(self, *, headers: Any, raw_body: bytes, binding: Any) -> ChannelInbound:
        _ = (headers, raw_body, binding)
        return ChannelInbound(content="hello", reply_context={"chat": "c-1"})

    async def open_delivery(
        self, *, reply_context: dict[str, Any], prior_aliases: list[str], binding: dict[str, Any],
    ) -> ChannelDeliveryHandle:
        _ = binding
        self.opened_streams.append((dict(reply_context), list(prior_aliases)))
        handle = _RecordingDeliveryHandle(self, reply_context)
        self.handles.append(handle)
        return handle


class _AgentDecidedSimpleChannel(ChannelProvider):
    """Non-streaming test provider using deliver_outbound."""

    name = "agent_decided_simple_test"
    supports_streaming_delivery = False

    def __init__(self) -> None:
        self.delivered: list[tuple[dict[str, Any], str]] = []

    def verify_and_resolve(self, *, headers: Any, raw_body: bytes, binding: Any) -> ChannelInbound:
        _ = (headers, raw_body, binding)
        return ChannelInbound(content="hello", reply_context={"chat": "c-1"})

    async def deliver_outbound(
        self,
        *,
        reply_context: dict[str, Any],
        text: str,
        binding: dict[str, Any],
        interaction: Any = None,
    ) -> ChannelDeliveryReceipt | None:
        _ = (binding, interaction)
        self.delivered.append((dict(reply_context), text))
        return ChannelDeliveryReceipt(message_ids=["simple-msg-1"])


class _InMemoryChannelRepo:
    """Minimal in-memory ChannelRepository double for ChannelIngressService tests."""

    def __init__(self) -> None:
        self.inbound_by_id: dict[str, dict[str, Any]] = {}
        self.response_items: dict[str, list[str]] = {}
        self.inbound_by_dedup: dict[str, str] = {}
        self.outbox_by_response: dict[str, dict[str, Any]] = {}
        self.conversations: dict[str, dict[str, Any]] = {}
        self.recorded_aliases: list[tuple[str, list[str], dict[str, Any] | None]] = []
        self.closed_questions = 0

    async def close_ended_channel_questions(self, **_kw: Any) -> None:
        self.closed_questions += 1

    async def claim_inbound(
        self,
        *,
        deployment_id: str,
        dedup_key: str,
        channel_name: str,
        payload: dict[str, Any],
        state: str,
        ignored_reason: str | None = None,
        context_excluded: bool = False,
        **extra: Any,
    ) -> tuple[dict[str, Any], str]:
        if dedup_key in self.inbound_by_dedup:
            existing = self.inbound_by_id[self.inbound_by_dedup[dedup_key]]
            return dict(existing), "in_progress"
        _payload_columns(payload)
        item_id = f"item-{len(self.inbound_by_id) + 1}"
        item = {
            "item_id": item_id,
            "deployment_id": deployment_id,
            "dedup_key": dedup_key,
            "channel_name": channel_name,
            "payload": dict(payload),
            "state": state,
            "ignored_reason": ignored_reason,
            "context_excluded": context_excluded,
            "explicit_attention": bool(payload.get("explicit_attention")),
            "owner_token": "owner-1",
            "generation": 1,
            **extra,
        }
        self.inbound_by_id[item_id] = item
        self.inbound_by_dedup[dedup_key] = item_id
        return dict(item), "claimed"

    async def note_explicit_attention(self, *, item_id: str) -> bool:
        item = self.inbound_by_id.get(item_id)
        if item is None:
            return False
        item["explicit_attention"] = True
        return True

    async def response_delivery_mode(self, *, response_id: str, **_kw: Any) -> str:
        items = [self.inbound_by_id[key] for key in self.response_items.get(response_id, ())]
        if any(item.get("recall") for item in items):
            return "recalled"
        if any(item["payload"].get("selection") == "agent_decided" for item in items):
            return "explicit"
        return "direct"

    async def response_delivery(self, *, response_id: str, **_kw: Any) -> tuple[str, dict[str, Any] | None]:
        mode = await self.response_delivery_mode(response_id=response_id)
        for key in reversed(list(self.response_items.get(response_id, ()))):
            payload = self.inbound_by_id[key]["payload"]
            if payload.get("selection") == "agent_decided":
                return mode, payload.get("reply_context")
        return mode, None

    async def get_inbound(self, item_id: str) -> dict[str, Any] | None:
        item = self.inbound_by_id.get(item_id)
        return dict(item) if item is not None else None

    async def bind_inbound_dispatch(
        self,
        *,
        item_id: str,
        owner_token: str,
        generation: int,
        session_id: str,
        conversation_key: str | None = None,
    ) -> None:
        _ = (owner_token, generation)
        item = self.inbound_by_id.get(item_id)
        if item is not None:
            item["session_id"] = session_id
            if conversation_key:
                item["resolved_conversation_key"] = conversation_key

    async def get_conversation(
        self, *, deployment_id: str, conversation_key: str, execution_user_id: str = "",
    ) -> dict[str, Any] | None:
        return self.conversations.get(f"{deployment_id}:{conversation_key}:{execution_user_id}")

    async def upsert_conversation(
        self,
        *,
        deployment_id: str,
        conversation_key: str,
        session_id: str,
        execution_user_id: str = "",
        **_kw: Any,
    ) -> dict[str, Any]:
        key = f"{deployment_id}:{conversation_key}:{execution_user_id}"
        row = {"deployment_id": deployment_id, "conversation_key": conversation_key, "session_id": session_id}
        self.conversations[key] = row
        return row

    async def create_outbox_entry(
        self,
        *,
        deployment_id: str,
        channel_name: str,
        session_id: str,
        response_seq: int,
        response_id: str,
        reply_context: dict[str, Any],
        conversation_key: str | None = None,
        streaming: bool = False,
        due: bool = True,
    ) -> dict[str, Any]:
        if response_id in self.outbox_by_response:
            return dict(self.outbox_by_response[response_id])
        entry = {
            "outbox_id": f"ob-{len(self.outbox_by_response) + 1}",
            "deployment_id": deployment_id,
            "channel_name": channel_name,
            "session_id": session_id,
            "response_seq": response_seq,
            "response_id": response_id,
            "reply_context": dict(reply_context),
            "conversation_key": conversation_key,
            "streaming": bool(streaming),
            "next_attempt_at": "2026-12-09T08:00:00Z" if due else None,
            "state": OUTBOX_PENDING,
            "lease_owner": None,
            "lease_generation": 0,
            "attempts": 0,
            "last_error": None,
            "delivery_aliases": [],
            "stream_started": False,
        }
        self.outbox_by_response[response_id] = entry
        return dict(entry)

    async def get_outbox_by_response(
        self, *, deployment_id: str, session_id: str, response_id: str,
    ) -> dict[str, Any] | None:
        _ = (deployment_id, session_id)
        entry = self.outbox_by_response.get(response_id)
        return dict(entry) if entry is not None else None

    async def complete_reply(
        self, *, deployment_id: str, session_id: str, response_id: str,
        reply_context: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        _ = (deployment_id, session_id)
        entry = self.outbox_by_response.get(response_id)
        if entry is None or entry["state"] != OUTBOX_PENDING or entry["next_attempt_at"] is not None:
            return None
        if reply_context is not None:
            entry["reply_context"] = dict(reply_context)
        entry["next_attempt_at"] = "2026-12-09T08:00:01Z"
        return dict(entry)

    async def discard_reply(
        self, *, deployment_id: str, session_id: str, response_id: str,
    ) -> bool:
        _ = (deployment_id, session_id)
        entry = self.outbox_by_response.get(response_id)
        if entry is None or entry["state"] != OUTBOX_PENDING or entry["next_attempt_at"] is not None:
            return False
        entry["state"] = OUTBOX_DELIVERED
        return True

    async def claim_outbox_for_delivery(self, outbox_id: str, *, owner: str) -> dict[str, Any] | None:
        for entry in self.outbox_by_response.values():
            if entry["outbox_id"] == outbox_id and entry["state"] == OUTBOX_PENDING and entry["next_attempt_at"] is not None:
                entry["state"] = OUTBOX_SENDING
                entry["lease_owner"] = owner
                entry["lease_generation"] += 1
                entry["next_attempt_at"] = None
                return dict(entry)
        return None

    async def mark_stream_started(self, outbox_id: str, *, owner: str, generation: int) -> bool:
        for entry in self.outbox_by_response.values():
            if entry["outbox_id"] == outbox_id and entry["lease_owner"] == owner and entry["lease_generation"] == generation:
                entry["stream_started"] = True
                return True
        return False

    async def record_delivery_aliases(
        self,
        outbox_id: str,
        *,
        owner: str,
        generation: int,
        aliases: list[str],
        interaction: dict[str, Any] | None = None,
    ) -> bool:
        for entry in self.outbox_by_response.values():
            if entry["outbox_id"] == outbox_id and entry["lease_owner"] == owner and entry["lease_generation"] == generation:
                entry["delivery_aliases"] = list(aliases)
                self.recorded_aliases.append((outbox_id, list(aliases), interaction))
                return True
        return False

    async def record_outbox_failure(
        self,
        outbox_id: str,
        *,
        owner: str,
        generation: int,
        error: str,
        backoff: Any,
        retry: bool = True,
    ) -> str | None:
        _ = backoff
        for entry in self.outbox_by_response.values():
            if entry["outbox_id"] == outbox_id and entry["lease_owner"] == owner and entry["lease_generation"] == generation:
                entry["attempts"] += 1
                entry["last_error"] = error
                entry["state"] = OUTBOX_PENDING if retry else OUTBOX_DEAD
                entry["lease_owner"] = None
                return str(entry["state"])
        return None

    async def mark_outbox_delivered(self, outbox_id: str, **kw: Any) -> bool:
        for entry in self.outbox_by_response.values():
            if entry["outbox_id"] == outbox_id:
                if "owner" in kw and (
                    entry["lease_owner"] != kw["owner"] or entry["lease_generation"] != kw.get("generation")
                ):
                    return False
                entry["state"] = OUTBOX_DELIVERED
                entry["lease_owner"] = None
                entry["next_attempt_at"] = None
                return True
        return False

    async def list_pending_outbox(self, **_kw: Any) -> list[dict[str, Any]]:
        return []

    async def advance_output_subscription(self, **_kw: Any) -> bool:
        return True


class _InMemoryFacts:
    """Minimal SessionRuntimeRepository double serving output rows and input links."""

    def __init__(self, rows: list[dict[str, Any]], response_items: dict[str, list[str]]) -> None:
        self._rows = rows
        self._response_items = response_items
        self._interactions: dict[str, dict[str, Any]] = {}

    async def read_output(
        self, _session_id: str, *, after_seq: int = 0, limit: int = 500,
    ) -> list[dict[str, Any]]:
        return [row for row in self._rows if int(row["seq"]) > after_seq][:limit]

    async def output_for_responses(
        self, _session_id: str, response_ids: list[str], *, through_seq: int,
    ) -> list[dict[str, Any]]:
        wanted = set(response_ids)
        return [
            row
            for row in self._rows
            if row.get("response_id") in wanted and int(row["seq"]) <= through_seq
        ]

    async def response_client_message_ids(self, _session_id: str, response_id: str) -> list[str]:
        return list(self._response_items.get(response_id, ()))

    async def get_interaction(self, _session_id: str, interaction_id: str) -> dict[str, Any] | None:
        return self._interactions.get(interaction_id)


def _card_part(tool_call_id: str, card_id: str, *, text: str) -> dict[str, Any]:
    return mark_engine_public_ui_frame(
        {
            "type": CARD_PART_TYPE,
            "id": f"tool-card:{tool_call_id}:{card_id}",
            "data": {
                "toolCallId": tool_call_id,
                "cardId": card_id,
                "kind": CHANNEL_REPLY_CARD,
                "text": text,
            },
        }
    )


def _response_rows(
    response_id: str,
    *,
    narration: str = "",
    channel_reply_text: str | None = None,
    error_text: str | None = None,
    interaction_id: str | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = [
        {"seq": 1, "response_id": response_id, "part": {"type": "start", "messageId": response_id}},
    ]
    seq = 2
    if narration:
        rows.extend(
            [
                {"seq": seq, "response_id": response_id, "part": {"type": "text-start", "id": "t1"}},
                {
                    "seq": seq + 1,
                    "response_id": response_id,
                    "part": {"type": "text-delta", "id": "t1", "delta": narration},
                },
                {"seq": seq + 2, "response_id": response_id, "part": {"type": "text-end", "id": "t1"}},
            ]
        )
        seq += 3
    if channel_reply_text is not None:
        rows.append(
            {
                "seq": seq,
                "response_id": response_id,
                "part": _card_part("tc-1", "crd_000000000000000000000001", text=channel_reply_text),
            }
        )
        seq += 1
    if error_text is not None:
        rows.append(
            {
                "seq": seq,
                "response_id": response_id,
                "part": {"type": "error", "errorText": error_text},
            }
        )
        seq += 1
    if interaction_id is not None:
        rows.append(
            {
                "seq": seq,
                "response_id": response_id,
                "part": {"type": "data-interaction", "data": {"interaction_id": interaction_id}},
            }
        )
        seq += 1
    rows.append(
        {"seq": seq, "response_id": response_id, "part": {"type": "finish", "finishReason": "stop"}}
    )
    return rows


def test_agent_decided_policy_validation_and_schema() -> None:
    assert DeploymentService._validate_attention_policy("agent_decided", is_channel=True) == "agent_decided"
    with pytest.raises(APIError):
        DeploymentService._validate_response_instruction("Check artifacts before replying.", policy="agent_decided")
    schema = get_deployment_schema([])
    policy_field = next(field for field in schema["fields"] if field["key"] == "attention_policy")
    assert "agent_decided" in policy_field["enum"]


async def test_channel_platform_mcp_injects_and_records_reply_card() -> None:
    regular = binding_mcp_server_definitions(
        {},
        session_source_type="channel",
        agent_id="agent-1",
        assistant_id=None,
        artifacts_enabled=True,
    )
    assert CHANNEL_PLATFORM_SERVER not in regular

    decided = binding_mcp_server_definitions(
        {},
        session_source_type=CHANNEL_AGENT_DECIDED_SOURCE_TYPE,
        agent_id="agent-1",
        assistant_id=None,
        artifacts_enabled=True,
    )
    assert decided[CHANNEL_PLATFORM_SERVER] == {"platform_server": CHANNEL_PLATFORM_SERVER}

    assert prepared_runtime_serves(SimpleNamespace(mcp_servers={}, agent_id="agent-1", assistant_id=None, artifacts_enabled=True, session_source_type="channel")) is True
    assert prepared_runtime_serves(SimpleNamespace(mcp_servers={}, agent_id="agent-1", assistant_id=None, artifacts_enabled=True, session_source_type=CHANNEL_AGENT_DECIDED_SOURCE_TYPE)) is False

    created_cards: list[dict[str, Any]] = []
    tool_cards = SimpleNamespace(create=AsyncMock(side_effect=lambda row: created_cards.append(dict(row))))
    binding = {"session_id": "sess-1", "user_id": "u-1", "scope_kind": "session"}
    session = {
        **binding,
        "agent_id": "agent-1",
        "source_type": CHANNEL_AGENT_DECIDED_SOURCE_TYPE,
        "session_kind": "agent_chat",
    }
    mode = AsyncMock(return_value="explicit")
    mcp = PlatformMCPService(
        channel_repo=SimpleNamespace(response_delivery_mode=mode),
        sessions_repo=SimpleNamespace(get_session=AsyncMock(return_value=session)),
        binding_repo=SimpleNamespace(get_binding=AsyncMock(return_value=binding)),
        agent_config=SimpleNamespace(get_agent_access_doc=AsyncMock(return_value={"agent_id": "agent-1"})),
        expose_port_service=None,
        tool_cards=tool_cards,
    )

    listed = await mcp.handle_jsonrpc("sess-1", CHANNEL_PLATFORM_SERVER, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert [tool["name"] for tool in listed["result"]["tools"]] == [REPLY_TO_CHANNEL_TOOL]

    called = await mcp.handle_jsonrpc(
        "sess-1",
        CHANNEL_PLATFORM_SERVER,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": REPLY_TO_CHANNEL_TOOL, "arguments": {"text": "问题 #42 已核实", "reason": "artifact_match"}},
        },
    )
    payload = json.loads(called["result"]["content"][0]["text"])
    assert payload["text"] == "问题 #42 已核实"
    assert created_cards[0]["kind"] == CHANNEL_REPLY_CARD
    assert created_cards[0]["data"] == {"text": "问题 #42 已核实", "reason": "artifact_match"}

    bad = await mcp.handle_jsonrpc(
        "sess-1",
        CHANNEL_PLATFORM_SERVER,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": REPLY_TO_CHANNEL_TOOL, "arguments": {"text": "   "}},
        },
    )
    assert bad["error"]["code"] == -32603

    mode.return_value = "recalled"
    recalled = await mcp.handle_jsonrpc(
        "sess-1", CHANNEL_PLATFORM_SERVER,
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": REPLY_TO_CHANNEL_TOOL, "arguments": {"text": "不应发群"}}},
    )
    result = recalled["result"]["structuredContent"]
    assert result["status"] == "recalled" and not result["recorded"] and not result["retryable"]
    assert "撤回" in result["message"] and "card" not in result
    assert len(created_cards) == 1

    assert await mcp.resolve_server("sess-1", CHANNEL_PLATFORM_SERVER) is not None
    regular_mcp = PlatformMCPService(
        sessions_repo=SimpleNamespace(get_session=AsyncMock(return_value={**session, "source_type": "channel"})),
        binding_repo=SimpleNamespace(get_binding=AsyncMock(return_value=binding)),
        agent_config=SimpleNamespace(get_agent_access_doc=AsyncMock(return_value={"agent_id": "agent-1"})),
        expose_port_service=None,
        tool_cards=tool_cards,
    )
    assert await regular_mcp.resolve_server("sess-1", CHANNEL_PLATFORM_SERVER) is None

    with pytest.raises(APIError):
        binding_mcp_server_definitions(
            {CHANNEL_PLATFORM_SERVER: {"type": "http", "url": "https://example.com"}},
            session_source_type=CHANNEL_AGENT_DECIDED_SOURCE_TYPE,
            agent_id="agent-1",
            assistant_id=None,
            artifacts_enabled=True,
        )


def test_reply_segments_separates_channel_reply_text_from_narration() -> None:
    rows = _response_rows("resp-1", narration="我先查一下 Artifact", channel_reply_text="正式群回复")
    replies = reply_segments("resp-1", rows)
    assert len(replies) == 1
    assert replies[0].text == "我先查一下 Artifact"
    assert replies[0].channel_reply_text == "正式群回复"


async def test_agent_decided_ingress_routes_unmentioned_and_explicit_messages() -> None:
    provider = _AgentDecidedStreamingChannel()
    register_channel(provider)
    channel_repo = _InMemoryChannelRepo()
    binding = {
        "deployment_id": "dep-1",
        "agent_id": "agent-1",
        "scene": "channel:agent_decided_test",
        "attention_policy": "agent_decided",
        "channel_prompt_template": "Only speak when a concrete bug needs follow-up.\n{{message}}",
        "enabled": True,
        "updated_at": "rev-1",
        "environment_name": get_settings().environment_name,
    }
    ingress = ChannelIngressService(
        deployment_repo=SimpleNamespace(get_by_id=AsyncMock(return_value=binding)),
        agent_repo=SimpleNamespace(get_agent=AsyncMock(return_value={"created_by": "u-owner", "template_name": "t"})),
        agent_service_getter=lambda: SimpleNamespace(),
        sessions_repo=SimpleNamespace(get_session=AsyncMock(return_value=None)),
        session_runtime=AsyncMock(),
        session_facts=_InMemoryFacts([], {}),
        channel_repo=channel_repo,  # type: ignore[arg-type]
        spawn_background_task=lambda coro, name="": coro.close(),
    )
    ingress._targets = SimpleNamespace(
        resolve=AsyncMock(return_value=SimpleNamespace(fields={"agent_id": "agent-1"}, kind="agent", target_id="agent-1", owner_user_id="u-owner")),
        start_conversation=AsyncMock(return_value={"session_id": "sess-1", "user_id": "u-owner"}),
    )  # type: ignore[assignment]

    ordinary = ChannelInbound(
        dedup_key="msg-ordinary",
        content="今天报表好像延迟了两分钟",
        conversation_key="grp-1",
        reply_context={"chat": "grp-1"},
        participant="alice",
        message_timestamp="2026-12-09T08:00:00Z",
    )
    receipt_ordinary = await ingress.ingest("dep-1", ordinary)
    assert receipt_ordinary.status == "accepted"
    assert ingress._targets.start_conversation.await_args.kwargs["source_type"] == CHANNEL_AGENT_DECIDED_SOURCE_TYPE
    saved_ordinary = channel_repo.inbound_by_id[receipt_ordinary.item_id]
    assert saved_ordinary["state"] == INBOUND_RECEIVED
    assert saved_ordinary["payload"]["selection"] == "agent_decided"
    assert saved_ordinary["payload"]["response_policy"] == {"mode": "agent_decided"}
    assert saved_ordinary["payload"]["channel_prompt_template"] == binding["channel_prompt_template"]

    mentioned = ChannelInbound(
        dedup_key="msg-mention",
        content="@bot 帮我查一下这个报错",
        conversation_key="grp-1",
        reply_context={"chat": "grp-1"},
        participant="alice",
        attention=ChannelAttention(is_mention=True),
    )
    receipt_mentioned = await ingress.ingest("dep-1", mentioned)
    assert receipt_mentioned.status == "accepted"
    saved_mentioned = channel_repo.inbound_by_id[receipt_mentioned.item_id]
    assert saved_mentioned["payload"]["selection"] == "agent_decided"
    assert saved_mentioned["explicit_attention"] is True
    assert saved_mentioned["payload"]["response_policy"]["mode"] == "agent_decided"

    wrapped = channel_agent_decided_content(
        "今天报表好像延迟了两分钟",
        context=[],
        participant="alice",
        timestamp="2026-12-09T08:00:00Z",
    )
    assert "未 @ 你" in wrapped
    assert "<channel_message" not in wrapped
    assert "reply_to_channel" in wrapped
    assert "今天报表好像延迟了两分钟" in wrapped


async def test_agent_decided_projection_and_delivery_silence_and_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _AgentDecidedStreamingChannel.deliver_outbound is ChannelProvider.deliver_outbound
    provider = _AgentDecidedStreamingChannel()
    deliver_outbound_spy = AsyncMock(wraps=provider.deliver_outbound)
    monkeypatch.setattr(provider, "deliver_outbound", deliver_outbound_spy)
    register_channel(provider)
    binding = {
        "deployment_id": "dep-1",
        "agent_id": "agent-1",
        "scene": "channel:agent_decided_test",
        "attention_policy": "agent_decided",
        "enabled": True,
        "environment_name": get_settings().environment_name,
    }

    # Case 1: Pure streaming provider, unmentioned silent turn -> 0 open_delivery, 0 deliver_outbound.
    channel_repo = _InMemoryChannelRepo()
    channel_repo.inbound_by_id["item-silent"] = {
        "item_id": "item-silent",
        "explicit_attention": False,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    silent_rows = _response_rows("resp-silent", narration="查完 Artifact，和我们无关，我就不打扰了。")
    facts = _InMemoryFacts(silent_rows, {"resp-silent": ["item-silent"]})
    channel_repo.response_items = facts._response_items
    ingress = ChannelIngressService(
        deployment_repo=SimpleNamespace(get_by_id=AsyncMock(return_value=binding)),
        agent_repo=SimpleNamespace(),
        agent_service_getter=lambda: SimpleNamespace(),
        sessions_repo=SimpleNamespace(),
        session_runtime=AsyncMock(),
        session_facts=facts,  # type: ignore[arg-type]
        channel_repo=channel_repo,  # type: ignore[arg-type]
        spawn_background_task=lambda coro, name="": coro.close(),
    )
    due = await ingress._project_subscription(
        {
            "deployment_id": "dep-1",
            "session_id": "sess-1",
            "channel_name": "agent_decided_test",
            "reply_context": {"chat": "grp-1"},
            "conversation_key": "grp-1",
            "after_seq": 0,
            "streaming": True,
        }
    )
    assert due == []
    assert channel_repo.outbox_by_response["resp-silent"]["streaming"] is True
    assert channel_repo.outbox_by_response["resp-silent"]["state"] == OUTBOX_DELIVERED
    assert deliver_outbound_spy.await_count == 0
    assert provider.opened_streams == []

    # Case 2: Unmentioned turn errors internally without reply_to_channel -> still silent, 0 open_delivery.
    channel_repo.inbound_by_id["item-err"] = {
        "item_id": "item-err",
        "explicit_attention": False,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    facts._rows = _response_rows("resp-err", error_text="internal tool timeout")
    facts._response_items["resp-err"] = ["item-err"]
    due_err = await ingress._project_subscription(
        {
            "deployment_id": "dep-1",
            "session_id": "sess-1",
            "channel_name": "agent_decided_test",
            "reply_context": {"chat": "grp-1"},
            "conversation_key": "grp-1",
            "after_seq": 0,
            "streaming": True,
        }
    )
    assert due_err == []
    assert channel_repo.outbox_by_response["resp-err"]["streaming"] is True
    assert channel_repo.outbox_by_response["resp-err"]["state"] == OUTBOX_DELIVERED
    assert provider.opened_streams == []

    # Case 3: Unmentioned turn calls reply_to_channel -> deferred at start, delivered at finish via open_delivery().
    channel_repo.inbound_by_id["item-reply"] = {
        "item_id": "item-reply",
        "explicit_attention": False,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    reply_rows = _response_rows(
        "resp-reply",
        narration="内部排查日志：已更新问题 #42 进度",
        channel_reply_text="问题 #42 已核实，影响范围是报表导出任务，已更新进度。",
    )
    facts._rows = list(reply_rows[:1])
    facts._response_items["resp-reply"] = ["item-reply"]
    due_reply_start = await ingress._project_subscription(
        {
            "deployment_id": "dep-1",
            "session_id": "sess-1",
            "channel_name": "agent_decided_test",
            "reply_context": {"chat": "grp-1"},
            "conversation_key": "grp-1",
            "after_seq": 0,
            "streaming": True,
        }
    )
    assert due_reply_start == []
    assert channel_repo.outbox_by_response["resp-reply"]["streaming"] is True
    assert channel_repo.outbox_by_response["resp-reply"]["next_attempt_at"] is None
    assert provider.opened_streams == []

    facts._rows = list(reply_rows)
    due_reply = await ingress._project_subscription(
        {
            "deployment_id": "dep-1",
            "session_id": "sess-1",
            "channel_name": "agent_decided_test",
            "reply_context": {"chat": "grp-1"},
            "conversation_key": "grp-1",
            "after_seq": 1,
            "streaming": True,
        }
    )
    assert len(due_reply) == 1
    assert due_reply[0]["streaming"] is True
    assert await ingress._deliver_outbox_row(due_reply[0]) is True
    assert deliver_outbound_spy.await_count == 0
    assert len(provider.opened_streams) == 1
    assert [ev.type for ev in provider.handles[-1].events] == [EVENT_TURN_STARTED, EVENT_SETTLED]
    settled_ev = provider.handles[-1].events[-1]
    assert settled_ev.text == "问题 #42 已核实，影响范围是报表导出任务，已更新进度。"
    assert settled_ev.interaction is None
    assert channel_repo.outbox_by_response["resp-reply"]["delivery_aliases"] == ["card-msg-1"]
    assert channel_repo.outbox_by_response["resp-reply"]["state"] == OUTBOX_DELIVERED

    # Case 4: Unmentioned turn raises an interaction (supports_interaction_actions=True) -> EVENT_SETTLED carries interaction.
    channel_repo.inbound_by_id["item-ask"] = {
        "item_id": "item-ask",
        "explicit_attention": False,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    facts._interactions["int-1"] = {
        "interaction_id": "int-1",
        "status": "open",
        "answer": None,
        "contract": {
            "interaction_id": "int-1",
            "response_id": "resp-ask",
            "tool_call_id": "tc-ask",
            "tool_name": "AskUserQuestion",
            "presentation": "form",
            "questions": [
                {
                    "id": "q1",
                    "header": "Target",
                    "question": "Which environment should I check?",
                    "multi_select": False,
                    "options": [{"label": "staging", "description": "Staging cluster"}],
                }
            ],
        },
    }
    facts._rows = _response_rows(
        "resp-ask",
        narration="内部推理：先确认环境",
        channel_reply_text="请确认需要排查哪个环境？",
        interaction_id="int-1",
    )
    facts._response_items["resp-ask"] = ["item-ask"]
    due_ask = await ingress._project_subscription(
        {
            "deployment_id": "dep-1",
            "session_id": "sess-1",
            "channel_name": "agent_decided_test",
            "reply_context": {"chat": "grp-1"},
            "conversation_key": "grp-1",
            "after_seq": 0,
            "streaming": True,
        }
    )
    assert len(due_ask) == 1
    assert due_ask[0]["streaming"] is True
    assert await ingress._deliver_outbox_row(due_ask[0]) is True
    assert deliver_outbound_spy.await_count == 0
    assert len(provider.opened_streams) == 2
    settled_ask = provider.handles[-1].events[-1]
    assert settled_ask.interaction is not None
    assert "请确认需要排查哪个环境？" in (settled_ask.text or "")
    assert "Which environment should I check?" in (settled_ask.text or "")
    assert "内部推理" not in (settled_ask.text or "")
    assert channel_repo.recorded_aliases[-1][2] is not None
    assert channel_repo.outbox_by_response["resp-ask"]["state"] == OUTBOX_DELIVERED

    # Case 4b: Race where interaction closes before delivery runs and no reply_to_channel text -> 0 open_delivery.
    channel_repo.inbound_by_id["item-ask-closed"] = {
        "item_id": "item-ask-closed",
        "explicit_attention": False,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    facts._interactions["int-closed"] = {"interaction_id": "int-closed", "status": "answered", "answer": {}}
    facts._rows = _response_rows("resp-ask-closed", narration="内部推理", interaction_id="int-closed")
    facts._response_items["resp-ask-closed"] = ["item-ask-closed"]
    due_closed = await ingress._project_subscription(
        {
            "deployment_id": "dep-1",
            "session_id": "sess-1",
            "channel_name": "agent_decided_test",
            "reply_context": {"chat": "grp-1"},
            "conversation_key": "grp-1",
            "after_seq": 0,
            "streaming": True,
        }
    )
    assert len(due_closed) == 1
    assert await ingress._deliver_outbox_row(due_closed[0]) is True
    assert len(provider.opened_streams) == 2
    assert channel_repo.outbox_by_response["resp-ask-closed"]["state"] == OUTBOX_DELIVERED

    # Case 5: Non-streaming provider (supports_streaming_delivery=False) routes to deliver_outbound().
    simple_provider = _AgentDecidedSimpleChannel()
    register_channel(simple_provider)
    simple_binding = {
        "deployment_id": "dep-simple",
        "agent_id": "agent-1",
        "scene": "channel:agent_decided_simple_test",
        "attention_policy": "agent_decided",
        "enabled": True,
        "environment_name": get_settings().environment_name,
    }
    simple_ingress = ChannelIngressService(
        deployment_repo=SimpleNamespace(get_by_id=AsyncMock(return_value=simple_binding)),
        agent_repo=SimpleNamespace(),
        agent_service_getter=lambda: SimpleNamespace(),
        sessions_repo=SimpleNamespace(),
        session_runtime=AsyncMock(),
        session_facts=facts,  # type: ignore[arg-type]
        channel_repo=channel_repo,  # type: ignore[arg-type]
        spawn_background_task=lambda coro, name="": coro.close(),
    )
    channel_repo.inbound_by_id["item-simple"] = {
        "item_id": "item-simple",
        "explicit_attention": False,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    facts._rows = _response_rows(
        "resp-simple",
        narration="内部排查过程不对外展示",
        channel_reply_text="简单渠道最终回复",
    )
    facts._response_items["resp-simple"] = ["item-simple"]
    due_simple = await simple_ingress._project_subscription(
        {
            "deployment_id": "dep-simple",
            "session_id": "sess-1",
            "channel_name": "agent_decided_simple_test",
            "reply_context": {"chat": "grp-simple"},
            "conversation_key": "grp-simple",
            "after_seq": 0,
            "streaming": False,
        }
    )
    assert len(due_simple) == 1
    assert due_simple[0]["streaming"] is False
    assert await simple_ingress._deliver_outbox_row(due_simple[0]) is True
    assert simple_provider.delivered == [({"chat": "grp-simple"}, "简单渠道最终回复")]
    assert channel_repo.outbox_by_response["resp-simple"]["state"] == OUTBOX_DELIVERED

    # Case 6: A group mention alone never opens a stream.
    channel_repo.inbound_by_id["item-mention"] = {
        "item_id": "item-mention",
        "explicit_attention": True,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    facts._rows = _response_rows("resp-mention", narration="收到，马上帮你看。")
    facts._response_items["resp-mention"] = ["item-mention"]
    due_mention = await ingress._project_subscription(
        {
            "deployment_id": "dep-1",
            "session_id": "sess-1",
            "channel_name": "agent_decided_test",
            "reply_context": {"chat": "grp-1"},
            "conversation_key": "grp-1",
            "after_seq": 0,
            "streaming": True,
        }
    )
    assert due_mention == []
    assert len(provider.opened_streams) == 2
    assert channel_repo.outbox_by_response["resp-mention"]["state"] == OUTBOX_DELIVERED

    # Case 7: A merged mention only delivers the explicit reply, never internal narration.
    channel_repo.inbound_by_id["item-merged"] = {
        "item_id": "item-merged",
        "explicit_attention": False,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    merged_rows = _response_rows(
        "resp-merged", narration="内部核查中", channel_reply_text="报表恢复正常了。",
    )
    facts._rows = list(merged_rows[:1])
    facts._response_items["resp-merged"] = ["item-merged"]
    # Start boundary sees only unmentioned item -> streaming=True, deferred (next_attempt_at=None).
    assert (
        await ingress._project_subscription(
            {
                "deployment_id": "dep-1",
                "session_id": "sess-1",
                "channel_name": "agent_decided_test",
                "reply_context": {"chat": "grp-1"},
                "conversation_key": "grp-1",
                "after_seq": 0,
                "streaming": True,
            }
        )
        == []
    )
    assert channel_repo.outbox_by_response["resp-merged"]["streaming"] is True
    assert channel_repo.outbox_by_response["resp-merged"]["next_attempt_at"] is None
    # Before finish is projected in a subsequent tick, an explicit mention merges into resp-merged.
    channel_repo.inbound_by_id["item-mention-2"] = {
        "item_id": "item-mention-2",
        "explicit_attention": True,
        "payload": {"selection": "agent_decided", "response_policy": {"mode": "agent_decided", "instruction": ""}},
    }
    facts._rows = list(merged_rows)
    facts._response_items["resp-merged"] = ["item-merged", "item-mention-2"]
    due_merged = await ingress._project_subscription(
        {
            "deployment_id": "dep-1",
            "session_id": "sess-1",
            "channel_name": "agent_decided_test",
            "reply_context": {"chat": "grp-1"},
            "conversation_key": "grp-1",
            "after_seq": 1,
            "streaming": True,
        }
    )
    assert len(due_merged) == 1
    assert due_merged[0]["response_id"] == "resp-merged"
    assert due_merged[0]["streaming"] is True
    assert await ingress._deliver_outbox_row(due_merged[0]) is True
    assert len(provider.opened_streams) == 3
    assert provider.handles[-1].events[-1].text == "报表恢复正常了。"
    assert all("内部核查中" not in (event.text or "") for event in provider.handles[-1].events)
    assert channel_repo.outbox_by_response["resp-merged"]["state"] == OUTBOX_DELIVERED


async def test_agent_decided_source_type_propagates_to_prefetched_template_and_delegated_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import astrabox.core.service.environment_access as env_access
    import astrabox.core.service.orchestrator.session_lifecycle.service as lifecycle_mod

    monkeypatch.setattr(env_access, "require_environment_access", AsyncMock(return_value=None))
    monkeypatch.setattr(lifecycle_mod, "require_environment_ownership", lambda _row: None)

    captured: list[dict[str, Any]] = []

    class _FakeSessionService:
        def schedule_user_profile_record(self, _user: Any) -> None:
            return None

        async def create_session_record(self, _user: Any, **kwargs: Any) -> dict[str, Any]:
            captured.append(dict(kwargs))
            return {
                "session_id": kwargs["session_id"],
                "session_kind": kwargs["session_kind"],
                "engine_kind": "claude_code",
                "user_id": _user.user_id,
                "state": "CREATING",
                "sandbox_generation": "gen-1",
                "runtime_recovery_owner": kwargs["runtime_recovery_owner"],
                "source_type": kwargs["source_type"],
            }

    spawned_templates: list[Any] = []

    class _FakeLifecycle(SessionLifecycleService):
        def _spawn_startup(
            self,
            session: dict[str, Any],
            *,
            owner: str,
            prefetched_template: Any = None,
        ) -> None:
            _ = (session, owner)
            spawned_templates.append(prefetched_template)

    lifecycle = _FakeLifecycle(
        sessions_repo=SimpleNamespace(),
        session_service=_FakeSessionService(),  # type: ignore[arg-type]
        agent_config=SimpleNamespace(),
        runtime_manager=SimpleNamespace(),
        runtime_subjects=SimpleNamespace(),
        assistant_workspace_service=SimpleNamespace(),
        spawn_background_task=lambda coro, name="": coro.close(),
    )
    admission = AgentConversationAdmission(
        template=AgentView(agent_id="agent-1", name="Agent", artifacts_enabled=True),
        definition_version=1,
        started_at=0.0,
    )
    user = UserContext(user_id="u-1")
    await lifecycle.create_session(
        user,
        session_kind="agent_chat",
        workspace_ref={"kind": "agent", "agent_id": "agent-1"},
        agent_id="agent-1",
        source_type=CHANNEL_AGENT_DECIDED_SOURCE_TYPE,
        agent_admission=admission,
    )
    assert len(spawned_templates) == 1
    prefetched = spawned_templates[0]
    assert prefetched.session_source_type == CHANNEL_AGENT_DECIDED_SOURCE_TYPE
    assert prepared_runtime_serves(prefetched) is False
    resolved_servers = runtime_mcp_servers_for_binding(
        prefetched.mcp_servers,
        proxy_base_url="http://127.0.0.1:8000",
        deployment_id="sess-1",
        session_source_type=prefetched.session_source_type,
        agent_id=prefetched.agent_id,
        assistant_id=prefetched.assistant_id,
        artifacts_enabled=prefetched.artifacts_enabled,
    )
    assert CHANNEL_PLATFORM_SERVER in resolved_servers

    integration_calls: list[tuple[str, str, str | None]] = []

    async def _start_integration(u: UserContext, aid: str, *, source_type: str = "channel") -> dict[str, Any]:
        integration_calls.append((u.user_id, aid, source_type))
        return {"session_id": "sess-int", "user_id": u.user_id}

    targets = ConversationTargets(
        agent_repo=SimpleNamespace(),
        agent_service_getter=lambda: SimpleNamespace(start_integration_conversation=_start_integration),
        assistant_service_getter=None,
        assistant_catalog_repo=SimpleNamespace(),  # type: ignore[arg-type]
    )
    await targets.start_conversation(
        ConversationTarget(kind="agent", target_id="agent-1", owner_user_id="u-owner", name="Agent"),
        user,
        source_type=CHANNEL_AGENT_DECIDED_SOURCE_TYPE,
        execution_account=True,
    )
    assert integration_calls == [("u-1", "agent-1", CHANNEL_AGENT_DECIDED_SOURCE_TYPE)]
