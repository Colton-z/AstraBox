"""Delivery of console inputs and engine continuations in a subscribed Session."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, update

from astrabox.common.utils.user_context import UserContext
from astrabox.core.service.orchestrator.engine.runtime import ResponseOutput
from astrabox.persistence.sql import execute
from astrabox.persistence.sql.models.channels import ChannelOutbox
from astrabox.persistence.sql.models.deployments import Deployment
from astrabox.providers.channel_satori import GatewayChannelProvider
from astrabox.seams.channel import EVENT_PROGRESS, EVENT_SETTLED, ChannelAttention
from tests.unit.deployments._channel_store import seed_binding
from tests.unit.deployments.channel_agent_decided_test import _card_part
from tests.unit.deployments.channel_group_input_test import (
    _StreamProvider,
    _ask_to_reply,
    _group_agent,
    _message,
    _recall,
)
from tests.unit.deployments.channel_spine_reliability_test import (
    _RecorderChannel,
    _drain_spawned,
    _inputs,
    _run_spawned,
)


@pytest.fixture(params=[False, True], ids=["simple", "streaming"])
async def provider(database, request):
    await seed_binding("wh-1", attention_policy="agent_decided")
    return _StreamProvider() if request.param else _RecorderChannel()


async def _subscribe(provider, *, policy="agent_decided", attention=None):
    _, ingress, runtime, tasks = _group_agent(provider, policy=policy)
    await ingress.ingest("wh-1", _message(attention=attention))
    await _drain_spawned(tasks)
    first, = await _inputs()
    runtime.reply_text = None
    return ingress, runtime.session(first["session_id"]), tasks


async def _console(ingress, agent):
    await ingress._session_runtime.send(UserContext("creator"), agent.session_id, "check progress")
    assert len(await agent.take_pending()) == 1
    await agent.say("console notes")
    return agent.response_id


async def _publish(agent):
    result = await _ask_to_reply(agent.session_id, "public answer")
    await agent._commit([ResponseOutput(
        None, agent.response_id, _card_part("tc-1", result["card"], text=result["text"]),
    )])


def _visible(provider):
    if isinstance(provider, _StreamProvider):
        return [event.text for _, event in provider.emitted_events if event.type == EVENT_SETTLED]
    return [text for _, text in provider.delivered]


def _silent(provider):
    if isinstance(provider, _StreamProvider):
        assert provider.opened_streams == []
        assert provider.emitted_events == []
    else:
        assert provider.delivered == []


@pytest.mark.parametrize("publish_last", [False, True])
async def test_console_and_four_engine_responses_share_only_a_chosen_result(provider, publish_last):
    ingress, agent, tasks = await _subscribe(provider)
    sid = agent.session_id
    console = await _console(ingress, agent)
    await agent.finish()
    await _drain_spawned(tasks)
    ids = [console]
    for n in range(4):
        _silent(provider)
        ids.append(await agent.start_on_its_own(f"private check {n}"))
        if n == 3 and publish_last:
            await _publish(agent)
        await agent.finish()
        await _drain_spawned(tasks)
    assert len(set(ids)) == 5
    transcript = await ingress._facts.read_output(sid, after_seq=0)
    for n, rid in enumerate(ids):
        response = await ingress._facts.get_response(sid, rid)
        assert response["origin"] == ("input" if n == 0 else "engine")
        inputs = await ingress._facts.inputs_for_response(sid, rid)
        assert [row["source"] for row in inputs] == (["console"] if n == 0 else [])
        text = "".join(row["part"].get("delta", "") for row in transcript if row["response_id"] == rid)
        assert ("console notes" if n == 0 else f"private check {n - 1}") in text
    if publish_last:
        assert _visible(provider) == ["public answer"]
        if isinstance(provider, _StreamProvider):
            assert len(provider.opened_streams) == 1
            assert not any(event.type == EVENT_PROGRESS for _, event in provider.emitted_events)
    else:
        _silent(provider)


async def test_group_route_is_private_before_the_runtime_takes_its_first_input(provider):
    _, ingress, runtime, tasks = _group_agent(provider)
    runtime.reply_text = None
    await ingress.ingest("wh-1", _message(attention=None))
    await _run_spawned(tasks)
    first, = await _inputs()
    assert first["state"] == "pending"
    agent = runtime.session(first["session_id"])
    rid = await agent.reply_on_its_own("startup task")
    await _drain_spawned(tasks)
    _silent(provider)
    assert await agent.take_pending()
    await agent.finish()
    await _drain_spawned(tasks)
    assert await ingress._channel_repo.response_delivery_mode(
        session_id=agent.session_id, response_id=rid, deployment_id="wh-1",
    ) == "explicit"


@pytest.mark.parametrize("origin", ["console", "engine"])
@pytest.mark.parametrize("end", ["cancel", "publish"])
async def test_no_open_until_explicit_reply_at_turn_end(provider, origin, end):
    ingress, agent, tasks = await _subscribe(provider)
    sid = agent.session_id
    if origin == "console":
        rid = await _console(ingress, agent)
    else:
        rid = await agent.start_on_its_own("private research")
    entry = await ingress._channel_repo.get_outbox_by_response(
        deployment_id="wh-1", session_id=sid, response_id=rid,
    )
    if end == "cancel":
        await agent.interrupted()
    else:
        await _publish(agent)
        await agent.say("private closing notes")
        await agent.finish()
    await _drain_spawned(tasks)
    assert entry["next_attempt_at"] is None
    if end == "cancel":
        assert (await ingress._facts.get_response(sid, rid))["outcome"] == "cancelled"
        _silent(provider)
    else:
        assert _visible(provider) == ["public answer"]
        if isinstance(provider, _StreamProvider):
            assert len(provider.opened_streams) == 1
            assert not any(event.type == EVENT_PROGRESS for _, event in provider.emitted_events)


@pytest.mark.parametrize(("policy", "attention"), [
    ("agent_decided", ChannelAttention(is_direct_message=True)),
    ("all", None),
    ("mentions", ChannelAttention(is_mention=True)),
])
async def test_private_messages_and_other_policies_keep_direct_delivery(provider, policy, attention):
    ingress, agent, tasks = await _subscribe(provider, policy=policy, attention=attention)
    await _console(ingress, agent)
    await agent.finish()
    await agent.reply_on_its_own("background result")
    await _drain_spawned(tasks)
    assert _visible(provider) == ["the reply", "console notes", "background result"]


async def test_scheduled_notification_in_agent_decided_group_is_direct(provider):
    ingress, agent, tasks = await _subscribe(provider)
    await ingress._session_runtime.send_as(
        agent.session_id, "daily report", author_user_id="creator", source="schedule",
    )
    await agent.take_pending()
    await agent.say("scheduled result")
    await agent.finish()
    await _drain_spawned(tasks)
    assert _visible(provider) == ["scheduled result"]


async def test_unmentioned_group_quote_only_allows_the_direct_answer(provider):
    ingress, agent, tasks = await _subscribe(provider, attention=ChannelAttention(is_reply_to_agent=True))
    await _console(ingress, agent)
    await agent.finish()
    await agent.reply_on_its_own("background notes")
    await _drain_spawned(tasks)
    assert _visible(provider) == ["the reply"]


async def test_a_queued_withdrawal_is_not_the_trigger_of_an_open_engine_response(provider):
    ingress, agent, tasks = await _subscribe(provider)
    await agent.start_on_its_own("checking")
    await ingress.ingest("wh-1", _message("unrelated"))
    await _run_spawned(tasks)
    await ingress.ingest("wh-1", _recall("unrelated"))
    assert (await _inputs())[-1]["source"] == "channel_recall"
    await _publish(agent)
    await agent.finish()
    await _drain_spawned(tasks)
    assert _visible(provider) == ["public answer"]
    # The withdrawn input is still protected before its response starts.
    result = await _ask_to_reply(agent.session_id, "withdrawn answer")
    assert result["status"] == "recalled"


async def test_a_later_input_joining_a_background_response_cannot_publish_its_work(provider):
    ingress, agent, tasks = await _subscribe(provider)
    rid = await agent.start_on_its_own("private progress")
    await ingress.ingest("wh-1", _message("followup", attention=ChannelAttention(is_reply_to_agent=True)))
    await _run_spawned(tasks)
    assert await agent.take_pending() and agent.response_id == rid
    await _publish(agent)
    await agent.finish()
    await _drain_spawned(tasks)
    assert _visible(provider) == ["public answer"]


async def test_retry_uses_the_original_group_policy_after_a_new_direct_turn(provider, monkeypatch):
    ingress, agent, tasks = await _subscribe(provider)
    rid = await agent.start_on_its_own("confidential")
    await _publish(agent)
    deployment = Deployment.__table__
    await execute(update(deployment).where(deployment.c.deployment_id == "wh-1").values(attention_policy="all"))
    ingress._deployment_repo.get_by_id.return_value.update(attention_policy="all", updated_at="revision-2")
    with monkeypatch.context() as patch:
        method = "open_delivery" if isinstance(provider, _StreamProvider) else "deliver_outbound"
        patch.setattr(provider, method, AsyncMock(side_effect=RuntimeError("temporarily unavailable")))
        await agent.finish()
        await _run_spawned(tasks)
    entry = await ingress._channel_repo.get_outbox_by_response(
        deployment_id="wh-1", session_id=agent.session_id, response_id=rid,
    )
    assert entry["state"] == "PENDING" and entry["attempts"] == 1
    _silent(provider)
    await ingress.ingest("wh-1", _message("next"))
    await _run_spawned(tasks)
    assert await agent.take_pending()
    await agent.say("direct reply")
    await agent.finish()
    await agent.reply_on_its_own("new direct result")
    outbox = ChannelOutbox.__table__
    await execute(update(outbox).where(outbox.c.outbox_id == entry["outbox_id"]).values(next_attempt_at=func.now()))
    await _drain_spawned(tasks)
    assert _visible(provider) == ["public answer", "direct reply", "new direct result"]


@pytest.mark.parametrize("platform", ["telegram", "slack"])
async def test_engine_reply_keeps_route_without_quoting_an_unrelated_message(database, platform):
    await seed_binding("wh-1", attention_policy="agent_decided")
    gateway = AsyncMock()
    gateway.deliver.return_value = ["posted"]
    provider = GatewayChannelProvider({"name": "recorder", "label": "Group"}, gateway=gateway)
    _, ingress, runtime, tasks = _group_agent(provider)
    address = {"platform": platform, "self_id": "bot", "channel_id": "room", "message_id": "first"}
    await ingress.ingest("wh-1", replace(_message(attention=None), reply_context=address))
    await _drain_spawned(tasks)
    first, = await _inputs()
    agent = runtime.session(first["session_id"])
    await agent.start_on_its_own("draft")
    await _publish(agent)
    await agent.finish()
    await _drain_spawned(tasks)
    gateway.deliver.assert_awaited_once()
    payload = gateway.deliver.await_args.args[1]
    assert payload["text"] == "public answer"
    assert payload["channel_id"] == "room"
    assert payload["message_id"] == ("first" if platform == "slack" else "")
