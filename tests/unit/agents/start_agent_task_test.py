"""The agents MCP server submits one durable A2A task from a bound conversation."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from astrabox.core.service import environment_access
from astrabox.core.service.orchestrator import service_registry
from astrabox.core.service.orchestrator.agent.agent_a2a_service import AgentA2AService
from astrabox.core.service.orchestrator.agent.agent_service import AgentService
from astrabox.core.service.orchestrator.platform_mcp_service import PlatformMCPService
from astrabox.core.service.orchestrator.runtime.mcp_servers import CHANNEL_AGENT_DECIDED_SOURCE_TYPE
from astrabox.core.service.orchestrator.session_lifecycle.service import SessionLifecycleService
from astrabox.core.service.orchestrator.session_runtime.service import SessionRuntimeService
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.repository.session_runtime_repository import SessionRuntimeRepository
from astrabox.persistence.sql import fetch_all
from astrabox.persistence.sql.models.platform import AgentTaskReference
from astrabox.persistence.sql.models.sessions import Session, SessionInput
from tests.unit._agent_ledger import create_agent

pytestmark = pytest.mark.usefixtures("database")
_FIRST = {"agent_id": "target", "message_id": "m1", "message": "Check yesterday's total"}


async def _setup(monkeypatch, *, mode="selected", selected=("target",), visibility="allowlist", enabled=True):
    """Use the real creation key, admission, reservations and input journal without a sandbox."""
    await create_agent("source", a2a_access=mode, a2a_agent_ids=list(selected))
    await create_agent("target", visibility=visibility, allowed_user_ids=["executor"], enabled=enabled)
    sessions = SessionRepository()
    await sessions.create_session({
        "session_id": "group", "user_id": "executor", "org_id": "org", "agent_id": "source",
        "session_kind": "agent_chat", "state": "READY", "source_type": CHANNEL_AGENT_DECIDED_SOURCE_TYPE,
    })

    async def create_record(user, **kwargs):
        return await sessions.create_session({
            "session_id": kwargs["session_id"], "user_id": user.user_id, "org_id": user.org_id,
            "agent_id": kwargs["agent_id"], "session_kind": kwargs["session_kind"], "engine_kind": "claude_code",
            "state": "CREATING", "source_type": kwargs["source_type"], "title": kwargs["title"],
        }, expected_agent_version=kwargs["expected_agent_version"])

    config = SimpleNamespace(resolve_agent_definition=AsyncMock(return_value=SimpleNamespace(agent_id="target")))
    lifecycle = SessionLifecycleService(
        sessions_repo=sessions, agent_config=config, runtime_manager=None, runtime_subjects=None,
        assistant_workspace_service=None, spawn_background_task=None,
        session_service=SimpleNamespace(record_user_profile=AsyncMock(), create_session_record=create_record),
    )
    runtime = SessionRuntimeService(
        sessions=sessions, repo=SessionRuntimeRepository(), feed=None,
        host=SimpleNamespace(ensure=AsyncMock()), folds=None,
    )
    agents = AgentService(
        platform_service=SimpleNamespace(_session_lifecycle=lifecycle, session_runtime=runtime),
        sessions_repo=sessions, runtime_manager=None, agent_config=config,
    )
    service = AgentA2AService(agent_service=agents)
    monkeypatch.setattr(service_registry, "get_agent_a2a_service", lambda: service)
    monkeypatch.setattr(service_registry, "get_agent_service", lambda: agents)
    mcp = PlatformMCPService(
        sessions_repo=sessions, binding_repo=SimpleNamespace(get_binding=AsyncMock(return_value=None)),
        agent_config=config, expose_port_service=None, deployment_service_getter=lambda: None,
    )
    return mcp, runtime


async def _call(mcp, name="start_agent_task", args=None, *, source="group"):
    return await mcp.handle_jsonrpc(source, "agents", {
        "id": 1, "method": "tools/call", "params": {"name": name, "arguments": _FIRST if args is None else args},
    })


async def _targets():
    return await fetch_all(select(Session.__table__).where(Session.agent_id == "target"))


async def _inputs():
    return await fetch_all(select(SessionInput.__table__).order_by(SessionInput.created_at))


async def test_new_task_from_channel_and_existing_conversation_keep_their_own_context(monkeypatch):
    mcp, _ = await _setup(monkeypatch)
    tools = await mcp.handle_jsonrpc("group", "agents", {"id": 0, "method": "tools/list"})
    schemas = {tool["name"]: tool["inputSchema"] for tool in tools["result"]["tools"]}
    assert set(schemas) == {"list_agent_conversations", "start_agent_task", "send_agent_message",
                            "get_agent_task", "answer_agent_task", "list_agent_peers", "get_agent_card",
                            "list_agent_tasks", "cancel_agent_task"}
    assert set(schemas["start_agent_task"]["required"]) == set(_FIRST)
    assert "session_id" not in schemas["start_agent_task"]["properties"]
    assert "session_id" in schemas["send_agent_message"]["required"]
    assert "error" in await _call(mcp, "send_agent_message")
    for sid in (" ", "missing", "group"):
        assert "error" in await _call(mcp, "send_agent_message", {**_FIRST, "session_id": sid})
    assert "error" in await _call(mcp, args={**_FIRST, "session_id": "group"})
    assert "error" in await _call(mcp, args={**_FIRST, "message": " "})
    assert "error" in await _call(mcp, args={**_FIRST, "message_id": " "})
    assert "error" in await _call(mcp, args={**_FIRST, "user_id": "owner"})
    assert not await _targets()

    receipt = await _call(mcp)
    assert "result" in receipt, receipt
    first = receipt["result"]["structuredContent"]
    task, sid, context = first["task"], first["session_id"], first["context_id"]
    assert task["contextId"] == context and task["metadata"]["session_id"] == sid != "group"
    assert task["metadata"]["origin"]["id"] == "group"
    session, = await _targets()
    assert (session["session_id"], session["source_type"], session["user_id"], session["org_id"]) == (
        sid, "a2a", "executor", "org",
    )
    sent, = await _inputs()
    assert sent["client_message_id"] == task["id"] and sent["author_user_id"] == "executor"
    assert sent["source"] == "a2a" and "not a direct user instruction" in sent["content"]
    assert sent["content"].endswith(_FIRST["message"])
    assert (await mcp.resolve_server("group", "channel")) is not None
    assert (await mcp.resolve_server(sid, "channel")) is None
    fetched = await _call(mcp, "get_agent_task", {"agent_id": "target", "task_id": task["id"]})
    assert fetched["result"]["structuredContent"]["task"]["id"] == task["id"]
    listed = await _call(mcp, "list_agent_conversations", {"agent_id": "target"})
    listed_session, = listed["result"]["structuredContent"]["conversations"]
    assert listed_session["session_id"] == sid and listed_session["context_id"] == context
    reply = await _call(mcp, "send_agent_message", {
        **_FIRST, "session_id": sid, "message_id": "m2", "message": "Break it down by channel",
    })
    follow = reply["result"]["structuredContent"]["task"]
    assert follow["id"] != task["id"] and follow["contextId"] == context
    assert follow["metadata"]["session_id"] == sid
    other = (await _call(mcp, args={**_FIRST, "message_id": "m3"}))["result"]["structuredContent"]
    assert other["session_id"] != sid and other["context_id"] != context
    assert len(await _targets()) == 2 and len(await _inputs()) == 3
    assert (await SessionRepository().get_session("group"))["source_type"] == CHANNEL_AGENT_DECIDED_SOURCE_TYPE


async def test_a_message_id_cannot_be_replayed_from_another_source_session(monkeypatch):
    mcp, _ = await _setup(monkeypatch)
    assert "result" in await _call(mcp)
    await SessionRepository().create_session({
        "session_id": "other", "user_id": "executor", "org_id": "org", "agent_id": "source",
        "session_kind": "agent_chat", "state": "READY", "source_type": "agent",
    })
    refused = await _call(mcp, source="other")
    assert "messageId already identifies a different request" in refused["error"]["message"]
    assert len(await _targets()) == len(await _inputs()) == 1
    new = await _call(mcp, args={**_FIRST, "message_id": "new"}, source="other")
    assert new["result"]["structuredContent"]["task"]["metadata"]["origin"]["id"] == "other"


@pytest.mark.parametrize("cut", ["before_input", "after_input", "concurrent"])
async def test_replay_after_disconnect_or_concurrent_first_call_has_one_input(monkeypatch, cut):
    mcp, runtime = await _setup(monkeypatch)
    if cut != "concurrent":
        send = runtime.send_as

        async def disconnect(*args, **kwargs):
            if cut == "after_input":
                await send(*args, **kwargs)
            raise asyncio.CancelledError

        with monkeypatch.context() as patch:
            patch.setattr(runtime, "send_as", disconnect)
            with pytest.raises(asyncio.CancelledError):
                await _call(mcp)
        assert len(await _targets()) == 1
        assert len(await _inputs()) == int(cut == "after_input")
    replies = await asyncio.gather(*(_call(mcp) for _ in range(4)))
    assert all("result" in reply for reply in replies), replies
    tasks = [r["result"]["structuredContent"] for r in replies]
    assert len({(r["task"]["id"], r["session_id"], r["context_id"]) for r in tasks}) == 1
    conflict = await _call(mcp, args={**_FIRST, "message": "Changed instruction"})
    assert "messageId already identifies a different request" in conflict["error"]["message"]
    refs = await fetch_all(select(AgentTaskReference.__table__))
    assert sorted(r["kind"] for r in refs) == ["context", "task"]
    session, = await _targets()
    sent, = await _inputs()
    assert {r["session_id"] for r in refs} == {session["session_id"]} == {sent["session_id"]}
    assert sent["client_message_id"] == tasks[0]["task"]["id"]


@pytest.mark.parametrize("refusal", ["disabled", "not_selected", "private", "unavailable", "environment"])
async def test_denied_collaboration_never_creates_a_target_session(monkeypatch, refusal):
    mcp, _ = await _setup(
        monkeypatch, mode="disabled" if refusal == "disabled" else "selected",
        selected=() if refusal == "not_selected" else ("target",),
        visibility="private" if refusal == "private" else "public", enabled=refusal != "unavailable",
    )
    if refusal == "environment":
        monkeypatch.setattr(environment_access, "can_enter_environment", AsyncMock(return_value=False))
    reply = await _call(mcp)
    assert {
        "disabled": "platform MCP server not configured",
        "not_selected": "not available for collaboration",
        "private": "NOT_FOUND",
        "unavailable": "AGENT_DISABLED",
        "environment": "FORBIDDEN",
    }[refusal] in reply["error"]["message"]
    assert not await _targets() and not await _inputs()


async def test_peer_card_list_wait_reference_and_cancellation_are_scoped_to_current_delegator(monkeypatch):
    from astrabox.core.service.orchestrator.session_runtime.feed import SessionFeed

    mcp, runtime = await _setup(monkeypatch)
    service = service_registry.get_agent_a2a_service()
    service._platform._session_feed = SessionFeed()
    peers = await _call(mcp, "list_agent_peers", {})
    assert [item["agent_id"] for item in peers["result"]["structuredContent"]["agents"]] == ["target"]
    card = await _call(mcp, "get_agent_card", {"agent_id": "target"})
    assert card["result"]["structuredContent"]["card"]["capabilities"]["streaming"]
    assert "error" in await _call(mcp, "get_agent_card", {"agent_id": "source"})
    assert "error" in await _call(mcp, "list_agent_tasks", {"agent_id": "source"})
    assert not await _targets()
    first = (await _call(mcp))["result"]["structuredContent"]
    task_id = first["task"]["id"]
    args = {"agent_id": "target", "task_id": task_id}
    page = await _call(mcp, "list_agent_tasks", {
        "agent_id": "target", "status": "TASK_STATE_SUBMITTED", "context_id": first["context_id"],
    })
    result = page["result"]["structuredContent"]
    assert result["totalSize"] == 1 and result["tasks"][0]["id"] == task_id and result["nextPageToken"] == ""
    waited = await _call(mcp, "get_agent_task", {**args, "wait_seconds": 1, "history_length": 0})
    assert "history" not in waited["result"]["structuredContent"]["task"]
    assert "error" in await _call(mcp, "get_agent_task", {**args, "wait_seconds": 31})
    assert "error" in await _call(mcp, "list_agent_tasks", {"agent_id": "target", "status": "unknown"})
    for refs in ("string", [{}], [task_id] * 11, ["missing"]):
        assert "error" in await _call(mcp, args={**_FIRST, "message_id": "ref", "reference_task_ids": refs})
    referenced = await _call(mcp, args={
        **_FIRST, "message_id": "ref", "reference_task_ids": [task_id], "data": {"period": "yesterday"},
    })
    message = referenced["result"]["structuredContent"]["task"]["history"][0]
    assert message["referenceTaskIds"] == [task_id] and message["parts"][1]["data"] == {"period": "yesterday"}
    assert message["parts"][0]["text"] == _FIRST["message"]
    assert "Earlier tasks" in (await _inputs())[-1]["content"]
    await SessionRepository().create_session({
        "session_id": "another", "user_id": "executor", "org_id": "org", "agent_id": "source",
        "session_kind": "agent_chat", "state": "READY",
    })
    other = await _call(mcp, "send_agent_message", {
        **_FIRST, "session_id": first["session_id"], "message_id": "other",
    }, source="another")
    assert other["result"]["structuredContent"]["task"]["contextId"] == first["context_id"]
    cancel = AsyncMock()
    monkeypatch.setattr(runtime, "cancel_input", cancel)
    assert "error" in await _call(mcp, "cancel_agent_task", args, source="another")
    cancel.assert_not_awaited()
    assert "result" in await _call(mcp, "cancel_agent_task", args)
    cancel.assert_awaited_once()
    assert cancel.await_args.kwargs["allowed"] == {first["task"]["metadata"]["input_id"]}
