"""Group inputs, recalls and explicit delivery against the real Session and channel stores."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.channel_context import (
    CHANNEL_PROMPT_VARIABLES,
    DEFAULT_CHANNEL_PROMPT_TEMPLATE,
    channel_agent_decided_content,
    validate_channel_prompt_template,
)
from astrabox.core.service.orchestrator.deployment_service import DeploymentService
from astrabox.core.service.orchestrator.engine.runtime import ResponseOutput
from astrabox.core.service.orchestrator.platform_mcp_service import PlatformMCPService
from astrabox.core.service.orchestrator.runtime.mcp_servers import CHANNEL_AGENT_DECIDED_SOURCE_TYPE
from astrabox.persistence.repository.channel_repository import CHANNEL_RECALL_SOURCE
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.sql import fetch_all
from astrabox.persistence.sql.models.sessions import InputAttachment
from astrabox.providers.channel_satori import GatewayChannelProvider
from astrabox.seams.channel import (
    EVENT_PROGRESS,
    EVENT_SETTLED,
    ChannelAttachment,
    ChannelAttention,
    ChannelInbound,
    ChannelRecall,
    FetchedAttachment,
    register_channel,
)
from tests.unit.deployments._channel_store import seed_binding
from tests.unit.deployments.channel_agent_decided_test import _AgentDecidedStreamingChannel, _card_part
from tests.unit.deployments.channel_spine_reliability_test import (
    _RecorderChannel,
    _authorization,
    _drain_spawned,
    _expire_and_recover,
    _inputs,
    _observation,
    _record,
    _run_spawned,
    _spine,
)

_IMAGE = ChannelAttachment("image", "image", "image.png")
_FILE = ChannelAttachment("file", "file", "data.csv")
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.fixture
async def binding(database):
    await seed_binding("wh-1")


class _MediaProvider(_RecorderChannel):
    def __init__(self):
        super().__init__()
        self.fetched: list[str] = []

    async def fetch_attachment(self, *, binding, attachment, max_bytes):
        self.fetched.append(attachment.src)
        if attachment.kind == "image":
            return FetchedAttachment(_PNG, attachment.title, "image/png")
        return FetchedAttachment(b"a,b\n1,2\n", attachment.title, "text/csv")


class _StreamProvider(_AgentDecidedStreamingChannel):
    name = "recorder"


async def _stored_names():
    files = InputAttachment.__table__.c
    return [
        row["name"] for row in await fetch_all(
            select(files.name).where(files.input_id.is_not(None)).order_by(files.ordinal)
        )
    ]


def _message(key="m", *, attention=ChannelAttention(is_mention=True), attachments=()):
    return ChannelInbound(
        content="original {{participant}}", dedup_key=key, participant="u-1",
        conversation_key="room", reply_context={"cb": "x"}, attention=attention,
        retain_context=True, message_timestamp="2026-10-01T00:01:00Z", attachments=attachments,
    )


def _recall(key="m"):
    return ChannelInbound(
        content="", conversation_key="room", dedup_key=f"delete-{key}",
        recall=ChannelRecall(key, "2026-10-01T00:02:00Z"),
    )


def _group_agent(provider, *, template=None, policy="agent_decided"):
    register_channel(provider)
    return _spine(binding_extra={
        "updated_at": "revision-1", "attention_policy": policy, "channel_prompt_template": template,
    })


def test_template_uses_only_message_facts_and_never_reinterprets_input():
    validate_channel_prompt_template(DEFAULT_CHANNEL_PROMPT_TEMPLATE)
    assert set(CHANNEL_PROMPT_VARIABLES) == {"participant", "mention", "timestamp", "context", "message"}
    data = dict(
        content="original {{mention}}\nsecond line", context=[], participant="u-1",
        timestamp="2026-10-01T00:01:00Z", mentioned=True,
    )
    assert channel_agent_decided_content(**data, template="History: {{context}}\n{{message}}") == data["content"]
    result = channel_agent_decided_content(**data)
    assert "已 @ 你" in result and data["content"] in result and "reply_to_channel" in result
    assert "channel_message" not in result and "respond=" not in result and data["timestamp"] not in result
    assert channel_agent_decided_content(
        **data, template="{{timestamp}} {{participant}} {{message}}",
    ) == f"{data['timestamp']} u-1 {data['content']}"


@pytest.mark.parametrize("template", [
    "no message", "", "{{message}}{{message}}", "{{context}}{{context}}{{message}}",
    "{{message}}{{prompt_prefix}}", "{{message}}{{response_instruction}}", "{{message}}{{credentials}}",
    "{{message}}{{a.b}}", "{{message}}{{", "{{message}}" + "x" * 4000, 1,
])
def test_invalid_template_is_refused_before_saving(template):
    with pytest.raises(APIError, match="channel_prompt_template"):
        DeploymentService._validate_channel_prompt_template(template, policy="agent_decided")


@pytest.mark.usefixtures("binding")
@pytest.mark.parametrize("order", ["observe-first", "authorize-first", "message-after-authorization", "direct"])
async def test_original_message_is_the_only_source_of_attachments(order):
    provider = _MediaProvider()
    _, ingress, _, tasks = _group_agent(provider, policy="mentions")
    observation = replace(_observation("m"), attachments=(_IMAGE, _FILE))
    authorization = replace(_authorization("m"), attachments=(ChannelAttachment("forged", "file", "bad.txt"),))
    direct = _message(attachments=(_IMAGE, _FILE))
    signals = {
        "observe-first": [observation, authorization],
        "authorize-first": [authorization, observation],
        "message-after-authorization": [authorization, direct],
        "direct": [direct],
    }
    for signal in signals[order]:
        await ingress.ingest("wh-1", signal)
    assert not provider.fetched
    await _run_spawned(tasks)
    assert (await ingress.ingest("wh-1", authorization)).status == "duplicate"
    assert len(await _inputs()) == 1
    assert provider.fetched == ["image", "file"]
    assert await _stored_names() == ["image.png", "data.csv"]


@pytest.mark.usefixtures("binding")
@pytest.mark.parametrize("fault", ["none", "before", "late-recall", "after"])
async def test_history_files_follow_frozen_ids_through_recovery(monkeypatch, fault):
    provider = _MediaProvider()
    _, ingress, _, tasks = _group_agent(provider, policy="mentions")
    repo = ingress._channel_repo
    ids = []
    for index, (key, attachment) in enumerate([("A", _IMAGE), ("B", _FILE), ("C", _FILE)]):
        earlier = replace(
            _observation(key, content=key + "-text"), attachments=(attachment,),
            message_timestamp=f"2026-10-01T00:00:0{index}Z",
        )
        ids.append((await ingress.ingest("wh-1", earlier)).item_id)
    await ingress.ingest("wh-1", _recall("C"))
    await ingress.ingest("wh-1", replace(_observation("other"), conversation_key="other", attachments=(_FILE,)))
    current = ChannelAttachment("current", "file", "current.csv")
    await ingress.ingest("wh-1", _authorization("D"))
    receipt = await ingress.ingest("wh-1", replace(
        _observation("D"), message_timestamp="2026-10-01T00:01:00Z", attachments=(current,),
    ))
    if fault != "none":
        target, method = (repo, "settle_inbound") if fault == "after" else (ingress, "_carried_attachments")
        with monkeypatch.context() as patch:
            patch.setattr(target, method, AsyncMock(side_effect=RuntimeError("simulated interruption")))
            await _run_spawned(tasks)
        item = await _record("wh-1", "D")
        assert item["frozen_input"]["context_item_ids"] == ids
        assert len(await _inputs()) == int(fault == "after")
        await ingress.ingest("wh-1", replace(_observation("late", content="late-text"), attachments=(_FILE,)))
        if fault == "late-recall":
            await ingress.ingest("wh-1", _recall("B"))
        await _expire_and_recover(ingress, receipt.item_id)
    await _run_spawned(tasks)
    sent, = await _inputs()
    assert "A-text" in sent["content"] and "C-text" not in sent["content"] and "late-text" not in sent["content"]
    assert ("B-text" in sent["content"]) == (fault != "late-recall")
    assert "被撤回" in sent["content"]
    files = [_IMAGE, current] if fault == "late-recall" else [_IMAGE, _FILE, current]
    assert provider.fetched == [file.src for file in files]
    assert await _stored_names() == [file.title for file in files]


@pytest.mark.usefixtures("binding")
@pytest.mark.parametrize("path", [
    "ordinary", "mention", "quoted-mention", "observation-first", "authorization-first",
    "message-first", "authorization-message", "dm", "quote",
])
@pytest.mark.parametrize("streaming", [False, True])
async def test_group_turn_carries_attention_but_never_directs_narration_to_the_group(path, streaming):
    provider = _StreamProvider() if streaming else _RecorderChannel()
    template = "Check the report.\n{{participant}} / {{mention}}\n{{message}}"
    service, ingress, runtime, tasks = _group_agent(provider, template=template)
    ordinary = _message(attention=None)
    observation = _observation("m", content=ordinary.content)
    auth = _authorization("m")
    signals = {
        "ordinary": [ordinary],
        "mention": [_message()],
        "quoted-mention": [_message(attention=ChannelAttention(is_reply_to_agent=True, is_mention=True))],
        "observation-first": [observation, auth],
        "authorization-first": [auth, observation],
        "message-first": [ordinary, auth],
        "authorization-message": [auth, ordinary],
        "dm": [_message(attention=ChannelAttention(is_direct_message=True, is_mention=True))],
        "quote": [_message(attention=ChannelAttention(is_reply_to_agent=True))],
    }
    for signal in signals[path]:
        await ingress.ingest("wh-1", signal)
    binding_doc = ingress._deployment_repo.get_by_id.return_value
    binding_doc["channel_prompt_template"] = "edited later {{message}}"
    binding_doc["attention_policy"] = "all"
    await _drain_spawned(tasks)
    sent, = await _inputs()
    direct = path in ("dm", "quote")
    if direct:
        assert sent["content"] == ordinary.content
    else:
        marker = "未 @ 你" if path == "ordinary" else "已 @ 你"
        assert sent["content"] == f"Check the report.\nu-1 / {marker}\n{ordinary.content}"
    assert service._test_agent_service.start_conversation.await_args.kwargs["source_type"] == CHANNEL_AGENT_DECIDED_SOURCE_TYPE
    if streaming:
        assert bool(provider.opened_streams) == direct
    else:
        assert [reply for _, reply in provider.delivered] == ([runtime.reply_text] if direct else [])
    binding_doc["attention_policy"] = "agent_decided"
    await ingress.ingest("wh-1", replace(ordinary, dedup_key="next"))
    await _drain_spawned(tasks)
    first, second = await _inputs()
    assert first["session_id"] == second["session_id"]
    assert second["content"] == "edited later " + ordinary.content


@pytest.mark.usefixtures("binding")
async def test_explicit_reply_quotes_its_turn_and_coalesces_only_identical_cards():
    gateway = AsyncMock()
    gateway.deliver.return_value = ["posted"]
    provider = GatewayChannelProvider({"name": "recorder", "label": "Group"}, gateway=gateway)
    _, ingress, runtime, tasks = _group_agent(provider)
    address = {"platform": "test", "self_id": "bot", "channel_id": "room", "direct": False}
    first = replace(
        _message("first", attention=ChannelAttention()),
        reply_context={**address, "message_id": "first", "user_id": "u-1"},
    )
    await ingress.ingest("wh-1", first)
    await _drain_spawned(tasks)
    gateway.deliver.assert_not_awaited()
    row, = await _inputs()
    session_id = row["session_id"]
    await ingress.ingest("wh-1", replace(
        _message("question"), participant="u-2",
        reply_context={**address, "message_id": "question", "user_id": "u-2"},
    ))
    await _run_spawned(tasks)
    agent = runtime.session(session_id)
    assert await agent.take_pending()
    for n, text in enumerate(("Answer", " Answer ", "Reference", "Answer")):
        result = await _ask_to_reply(session_id, text)
        await agent._commit([ResponseOutput(
            None, agent.response_id, _card_part(f"tc-{n}", result["card"], text=result["text"]),
        )])
    await agent.finish()
    await _drain_spawned(tasks)
    gateway.deliver.assert_awaited_once()
    payload = gateway.deliver.await_args.args[1]
    assert payload["message_id"] == "question"
    assert payload["channel_id"] == "room"
    assert payload["text"] == "Answer\n\nReference"
    subscription, = await ingress._channel_repo.session_output_subscriptions(session_id)
    assert subscription["reply_context"] == first.reply_context


def test_quoting_a_group_message_cannot_change_the_subscribed_route():
    provider = GatewayChannelProvider({"name": "recorder"})
    subscribed = {
        "platform": "test", "self_id": "bot", "guild_id": "org", "channel_id": "room",
        "user_id": "first", "message_id": "one", "direct": False,
    }
    trigger = {**subscribed, "message_id": "two", "user_id": "second", "callback_url": "unused"}
    assert provider.reply_context_for_turn(subscribed=subscribed, trigger=trigger) == {
        **subscribed, "message_id": "two",
    }
    for key in ("platform", "self_id", "guild_id", "channel_id", "direct"):
        assert provider.reply_context_for_turn(
            subscribed=subscribed, trigger={**trigger, key: "elsewhere"},
        ) == subscribed
    assert _RecorderChannel().reply_context_for_turn(
        subscribed={"callback_url": "pinned"}, trigger=trigger,
    ) == {"callback_url": "pinned"}


@pytest.mark.usefixtures("binding")
@pytest.mark.parametrize("when", ["first", "before-authorization", "before-observation", "queued", "accepting"])
async def test_recall_before_acceptance_suppresses_trigger(monkeypatch, when):
    provider = _MediaProvider()
    _, ingress, _, tasks = _group_agent(provider)
    if when == "before-authorization":
        await ingress.ingest("wh-1", replace(_observation("m"), attachments=(_FILE,)))
    elif when == "before-observation":
        await ingress.ingest("wh-1", _authorization("m"))
    elif when in ("queued", "accepting"):
        await ingress.ingest("wh-1", _message(attachments=(_FILE,)))
    if when == "accepting":
        original = ingress._session_runtime.send_as

        async def withdraw_before_commit(*args, **kwargs):
            await ingress.ingest("wh-1", _recall())
            return await original(*args, **kwargs)

        monkeypatch.setattr(ingress._session_runtime, "send_as", withdraw_before_commit)
    else:
        for _ in range(2):
            assert (await ingress.ingest("wh-1", _recall())).status == "recalled"
    if when == "first":
        await ingress.ingest("wh-1", _message(attachments=(_FILE,)))
    elif when == "before-authorization":
        await ingress.ingest("wh-1", _authorization("m"))
    elif when == "before-observation":
        await ingress.ingest("wh-1", _observation("m"))
    await _drain_spawned(tasks)
    assert not await _inputs() and not await _stored_names()
    assert not await fetch_all(select(InputAttachment.__table__.c.attachment_id))
    assert not provider.delivered
    assert provider.fetched == (["file"] if when == "accepting" else [])
    assert (await _record("wh-1", "m"))["state"] in ("IGNORED", "OBSERVED")


@pytest.mark.usefixtures("binding")
async def test_repeated_deletion_with_new_event_id_keeps_first_recall_and_allows_later_messages():
    provider = _MediaProvider()
    _, ingress, _, tasks = _group_agent(provider)
    first = _recall()
    second = replace(
        first, dedup_key="another-delete-event", recall=ChannelRecall("m", "2026-10-01T00:03:00Z"),
    )
    for deletion in (first, second, second):
        assert (await ingress.ingest("wh-1", deletion)).status == "recalled"
    with pytest.raises(RuntimeError, match="conversation identity"):
        await ingress.ingest("wh-1", replace(second, conversation_key="other-room"))
    await ingress.ingest("wh-1", _message(attachments=(_FILE,)))
    await ingress.ingest("wh-1", replace(_message("next"), content="new message"))
    await _run_spawned(tasks)
    row = await _record("wh-1", "m")
    assert row["recall"] == {"event_id": first.dedup_key, "timestamp": first.recall.timestamp}
    assert not row["session_id"] and not provider.fetched
    current, = await _inputs()
    assert "new message" in current["content"] and "original" not in current["content"]


@pytest.mark.usefixtures("binding")
async def test_original_arriving_between_recall_update_and_lookup_stays_withdrawn(monkeypatch):
    provider = _MediaProvider()
    _, ingress, _, tasks = _group_agent(provider)
    repository = ingress._channel_repo
    lookup = repository.get_message_record

    async def insert_before_lookup(**kwargs):
        monkeypatch.setattr(repository, "get_message_record", lookup)
        await ingress.ingest("wh-1", replace(_observation("m"), attachments=(_FILE,)))
        return await lookup(**kwargs)

    monkeypatch.setattr(repository, "get_message_record", insert_before_lookup)
    await ingress.ingest("wh-1", _recall())
    await ingress.ingest("wh-1", _authorization("m"))
    await _drain_spawned(tasks)
    row = await _record("wh-1", "m")
    assert row["state"] == "OBSERVED" and row["recall"]["event_id"] == "delete-m"
    assert not await _inputs() and not provider.fetched


async def _ask_to_reply(session_id, text):
    """Use the real session-scoped platform MCP address and persistent cards."""
    mcp = PlatformMCPService(
        sessions_repo=SessionRepository(),
        binding_repo=SimpleNamespace(get_binding=AsyncMock(return_value={"session_id": session_id})),
        agent_config=None, expose_port_service=None,
    )
    result = await mcp.handle_jsonrpc(
        session_id, "channel", {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "reply_to_channel", "arguments": {"text": text}},
        },
    )
    return result["result"]["structuredContent"]


@pytest.mark.usefixtures("binding")
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("when", ["before-tool", "after-tool", "before-delivery", "no-recall"])
async def test_recall_notifies_once_and_gates_mcp_and_delivery(when, streaming):
    provider = _StreamProvider() if streaming else _RecorderChannel()
    _, ingress, runtime, tasks = _group_agent(provider, template="{{message}}")
    await ingress.ingest("wh-1", _message())
    await _run_spawned(tasks)
    first, = await _inputs()
    session_id = first["session_id"]
    agent = runtime.session(session_id)
    await agent.take_pending()
    await agent.say("private research")
    await _run_spawned(tasks)
    assert not (provider.opened_streams if streaming else provider.delivered)

    async def withdraw():
        for _ in range(2):
            assert (await ingress.ingest("wh-1", _recall())).status == "recalled"
        replay = replace(
            _recall(), dedup_key="another-delete-event", recall=ChannelRecall("m", "2026-10-01T00:03:00Z"),
        )
        assert (await ingress.ingest("wh-1", replay)).status == "recalled"
        row, = await ingress._channel_repo.list_recent_inbound_for_deployment("wh-1")
        assert row["recall_timestamp"] == _recall().recall.timestamp
        assert "reply_text" not in row and "attachments" not in row

    if when == "before-tool":
        await withdraw()
    # Even a tool call before the runtime takes its queued notice sees the recall.
    result = await _ask_to_reply(session_id, "final answer")
    if when == "before-tool":
        assert result["status"] == "recalled" and result["retryable"] is False
        assert "未向群聊发送" in result["message"] and "card" not in result
    else:
        await agent._commit([ResponseOutput(
            None, agent.response_id, _card_part("tc-1", result["card"], text=result["text"]),
        )])
    if when == "after-tool":
        await withdraw()
    await agent.finish()
    if when == "before-delivery":
        await withdraw()
    await _run_spawned(tasks)
    rows = await _inputs()
    assert rows[0]["content"] == _message().content
    if when in ("before-tool", "after-tool"):
        original, notice = rows
        assert notice["source"] == CHANNEL_RECALL_SOURCE
        assert notice["client_message_id"] == "channel-recall:" + original["client_message_id"]
        assert "已撤回" in notice["content"] and "original" not in notice["content"]
        await agent.take_pending()
        assert (await _ask_to_reply(session_id, "should not be sent"))["status"] == "recalled"
        await agent.say("private acknowledgement")
        await agent.finish()
    else:
        assert len(rows) == 1  # A completed task is not restarted by a late recall.
    await _drain_spawned(tasks)
    if streaming:
        visible = [event.text for _, event in provider.emitted_events if event.type == EVENT_SETTLED]
        assert bool(provider.opened_streams) == (when == "no-recall")
        assert not any(event.type == EVENT_PROGRESS for _, event in provider.emitted_events)
    else:
        visible = [text for _, text in provider.delivered]
    assert visible == (["final answer"] if when == "no-recall" else [])

    # A stale recall must not block a new request in the same session.
    await ingress.ingest("wh-1", _message("next"))
    await _run_spawned(tasks)
    assert await agent.take_pending()
    assert "card" in await _ask_to_reply(session_id, "new request")
    await agent.finish()
    await _run_spawned(tasks)


@pytest.mark.usefixtures("binding")
async def test_recall_stops_open_stream_without_sending_a_final_message():
    provider = _StreamProvider()
    _, ingress, runtime, tasks = _group_agent(provider, policy="mentions")
    await ingress.ingest("wh-1", _message())
    await _run_spawned(tasks)
    first, = await _inputs()
    agent = runtime.session(first["session_id"])
    await agent.take_pending()
    await agent.say("already sent")
    delivery = asyncio.create_task(_run_spawned(tasks))
    try:
        async with asyncio.timeout(5):
            while not any(event.type == EVENT_PROGRESS for _, event in provider.emitted_events):
                await asyncio.sleep(0.01)
        count = len(provider.emitted_events)
        await ingress.ingest("wh-1", _recall())
        await agent.say("after withdrawal")
        await agent.finish()
        await delivery
        await _drain_spawned(tasks)
        assert len(provider.emitted_events) == count
        assert provider.handles[0].closed
    finally:
        if not delivery.done():
            delivery.cancel()
            await asyncio.gather(delivery, return_exceptions=True)


@pytest.mark.usefixtures("binding")
@pytest.mark.parametrize("conflict", ["sender", "conversation", "authorization-only"])
async def test_unmatched_authorization_never_fetches_media(conflict):
    provider = _MediaProvider()
    _, ingress, _, tasks = _group_agent(provider, policy="mentions")
    if conflict != "authorization-only":
        await ingress.ingest("wh-1", replace(_observation("m"), attachments=(_IMAGE,)))
    signal = replace(
        _authorization("m", participant="u-2" if conflict == "sender" else "u-1"),
        conversation_key="other" if conflict == "conversation" else "room", attachments=(_FILE,),
    )
    await ingress.ingest("wh-1", signal)
    await _run_spawned(tasks)
    assert not provider.fetched and not await _inputs()


@pytest.mark.usefixtures("binding")
async def test_frozen_attachment_lookup_defends_every_scope():
    provider = _MediaProvider()
    _, ingress, _, tasks = _group_agent(provider, policy="mentions")
    repo = ingress._channel_repo
    await seed_binding("wh-2")
    binding_doc = ingress._deployment_repo.get_by_id.return_value
    ids = []
    for key, dep, room, rev in [
        ("other-deployment", "wh-2", "room", "revision-1"),
        ("other-conversation", "wh-1", "other", "revision-1"),
        ("other-revision", "wh-1", "room", "revision-2"),
        ("same", "wh-1", "room", "revision-1"),
    ]:
        signal = replace(
            _observation(key), conversation_key=room, attachments=(ChannelAttachment(key),),
        )
        receipt = await ingress.ingest_resolved({**binding_doc, "deployment_id": dep, "updated_at": rev}, signal)
        ids.append(receipt.item_id)
    receipt = await ingress.ingest("wh-1", _message(attachments=(_FILE,)))
    await _run_spawned(tasks)
    item = await repo.get_inbound(receipt.item_id)
    item["frozen_input"]["context_item_ids"] = [*ids, item["item_id"]]
    history = await repo.frozen_context(item)
    assert [entry["message_id"] for entry in history] == ["same"]
    assert [source["src"] for entry in history for source in entry["attachments"]] == ["same"]
    assert provider.fetched == ["same", "file"]


@pytest.mark.usefixtures("binding")
@pytest.mark.parametrize("policy", ["mentions", "agent_decided"])
async def test_withdrawal_while_downloading_redacts_history_before_session_commit(monkeypatch, policy):
    provider = _MediaProvider()
    _, ingress, _, tasks = _group_agent(provider, policy=policy)
    await ingress.ingest("wh-1", replace(
        _observation("A", content="private history"), attachments=(_FILE,),
    ))
    await ingress.ingest("wh-1", _message())
    original = provider.fetch_attachment

    async def fetch_then_recall(**kwargs):
        fetched = await original(**kwargs)
        await ingress.ingest("wh-1", _recall("A"))
        return fetched

    monkeypatch.setattr(provider, "fetch_attachment", fetch_then_recall)
    await _run_spawned(tasks)
    sent, = await _inputs()
    assert "private history" not in sent["content"] and "被撤回" in sent["content"]
    assert "original {{participant}}" in sent["content"]
    assert provider.fetched == ["file"] and not await _stored_names()
    assert not await fetch_all(select(InputAttachment.__table__.c.attachment_id))


@pytest.mark.usefixtures("binding")
async def test_context_and_current_files_share_the_limit_and_per_file_failures():
    from astrabox.core.service.orchestrator.channel_ingress_service import MAX_ATTACHMENTS, MAX_ATTACHMENT_BYTES

    class LimitedProvider(_MediaProvider):
        async def fetch_attachment(self, *, binding, attachment, max_bytes):
            assert max_bytes == MAX_ATTACHMENT_BYTES
            if attachment.src == "oversize":
                raise APIError(code="INPUT_ATTACHMENT_TOO_LARGE", message="provider detail", status_code=413)
            return await super().fetch_attachment(binding=binding, attachment=attachment, max_bytes=max_bytes)

    provider = LimitedProvider()
    _, ingress, _, tasks = _group_agent(provider, policy="mentions")
    files = tuple(ChannelAttachment(f"f{i}", title=f"file-{i}.txt") for i in range(MAX_ATTACHMENTS))
    await ingress.ingest("wh-1", replace(_observation("A"), attachments=files))
    await ingress.ingest("wh-1", _message(attachments=(ChannelAttachment("oversize", title="large.csv"), _FILE)))
    await _run_spawned(tasks)
    sent, = await _inputs()
    assert provider.fetched == [file.src for file in files[2:]] + [_FILE.src]
    assert "2 earlier files" in sent["content"] and "large.csv: it is larger than" in sent["content"]
    assert "provider detail" not in sent["content"] and (await _stored_names())[-1] == _FILE.title


@pytest.mark.usefixtures("binding")
async def test_template_storage_reset_and_one_time_switch_from_judge_fields():
    from astrabox.persistence.repository.deployment_repository import DeploymentRepository
    from tests.unit.deployments.channel_provider_test import _service

    register_channel(_RecorderChannel())
    service = _service()
    repo = service._deployment_repo = DeploymentRepository()
    settings = dict(
        agent_id="agent-1", creator_user_id="u1", scene="channel:recorder", attention_policy="agent_decided",
    )
    template = "Answer only actionable issues.\n{{context}}\n{{message}}"
    for old in ({"prompt_prefix": "old"}, {"response_instruction": "respond=false"}):
        with pytest.raises(APIError, match="channel_prompt_template"):
            await service.create(**settings, **old)
    created = await service.create(**settings, channel_prompt_template=template)
    key = created["deployment_id"]
    assert (await repo.get_by_id(key))["channel_prompt_template"] == template

    async def patch(**values):
        return await service.update(key, agent_id="agent-1", patch=values)

    assert (await patch(enabled=False))["channel_prompt_template"] == template
    assert not (await patch(channel_prompt_template=None)).get("channel_prompt_template")
    with pytest.raises(APIError, match="channel_prompt_template"):
        await patch(attention_policy="mentions", channel_prompt_template=template)
    # Simulate a row stored by the old release. Correct all settings in one patch.
    await repo.update_for_deployment(key, "agent-1", {"prompt_prefix": "old", "response_instruction": "respond=false"})
    assert not (await patch(enabled=False))["enabled"]
    with pytest.raises(APIError, match="channel_prompt_template"):
        await patch(enabled=True)
    with pytest.raises(APIError, match="channel_prompt_template"):
        await patch(channel_prompt_template=template)
    saved = await patch(channel_prompt_template=template, prompt_prefix="", response_instruction=None)
    assert saved["channel_prompt_template"] == template and not saved.get("response_instruction")
    assert not saved["prompt_prefix"]
