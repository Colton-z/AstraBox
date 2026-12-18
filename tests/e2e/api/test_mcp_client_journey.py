"""A real MCP client, a key this deployment issued, and one whole conversation.

Everything about the facade has been proven in-process: the protocol handshake,
the tool surface, the scope fence. None of it has been proven against a running
deployment, which is where the identity middleware, the ASGI stack in front of
it and the key's own storage are real. This is that run.

The client is the vendor's own `ClientSession` over `streamable_http_client`,
not a hand-rolled JSON-RPC caller. A hand-rolled one proves that this
repository's encoder agrees with its own decoder, which is not the question.
The question is whether Claude Desktop or Cursor can talk to this facade.
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any, Iterator

import httpx
import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp_types.version import SUPPORTED_PROTOCOL_VERSIONS

from tests.e2e.api._sandbox_helpers import (
    OPEN_SESSIONS,
    agent_id as matrix_agent_id,
    data,
    deadline_after,
    recorded_input,
    release_session,
)

pytestmark = pytest.mark.e2e

REPLY_TIMEOUT_S = float(os.getenv("ASTRABOX_E2E_MCP_REPLY_TIMEOUT", "180"))

_TOOLS = {
    "list_agent_peers",
    "get_agent_card",
    "list_agent_conversations",
    "list_agent_tasks",
    "start_agent_task",
    "send_agent_message",
    "get_agent_task",
    "answer_agent_task",
    "cancel_agent_task",
}
#: States in which a task waits for nobody but the Agent.
_RUNNING = {"TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"}


@pytest.fixture
def issued_keys(e2e_client: httpx.Client) -> Iterator[list[str]]:
    """Keys minted by a test, revoked only if it passed.

    A key is server state, so it follows the same rule as a session: on a
    failure it stays, because reproducing the failure by hand needs the exact
    credential the run used. The deployment's operator can revoke it from the
    list; an automatic revoke would take the one thing that makes the scene
    re-runnable.
    """
    minted: list[str] = []
    yield minted
    if not minted:
        return
    listed = data(e2e_client.get("/api/v1/mcp-tokens")).get("tokens") or []
    by_name = {row.get("name"): row.get("token_id") for row in listed}
    for name in minted:
        token_id = by_name.get(name)
        if token_id:
            e2e_client.delete(f"/api/v1/mcp-tokens/{token_id}")


def _issue(client: httpx.Client, keys: list[str], *, name: str, scope: str) -> str:
    # 201: issuing a key creates a resource. Asserted here rather than relaxed
    # in the shared helper, so this route stays held to the status it promises.
    issued = data(
        client.post("/api/v1/mcp-tokens", json={"name": name, "scope": scope}), expect=201
    )
    keys.append(name)
    secret = str(issued.get("secret") or "")
    assert secret, "issuing a key must return its secret exactly once"
    return secret


def _mcp_session(base_url: str, secret: str) -> Any:
    return streamable_http_client(
        f"{base_url}/api/v1/mcp",
        http_client=httpx2.AsyncClient(
            base_url=base_url,
            timeout=REPLY_TIMEOUT_S,
            headers={"Authorization": f"Bearer {secret}"},
        ),
        terminate_on_close=False,
    )


async def test_a_converse_key_carries_a_client_through_a_whole_conversation(
    e2e_base_url: str,
    e2e_client: httpx.Client,
    issued_keys: list[str],
) -> None:
    secret = _issue(e2e_client, issued_keys, name="e2e-mcp-converse", scope="converse")

    async with _mcp_session(e2e_base_url, secret) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            initialized = await session.initialize()
            assert initialized.protocol_version in SUPPORTED_PROTOCOL_VERSIONS
            assert initialized.server_info.name == "astrabox-agents"

            tools = await session.list_tools()
            assert {tool.name for tool in tools.tools} == _TOOLS

            listed = await session.call_tool("list_agent_peers", {})
            assert listed.is_error is False
            agents = (listed.structured_content or {}).get("agents") or []
            matches = [item for item in agents if item.get("agent_id") == matrix_agent_id()]
            assert len(matches) == 1, (
                "the MCP facade did not expose this matrix engine's exact Investment "
                f"Agent once: expected={matrix_agent_id()!r} agents={agents}"
            )
            agent_id = matches[0]["agent_id"]

            started = await session.call_tool("start_agent_task", {
                "agent_id": agent_id,
                "message": "Reply with the single word MCPOK and nothing else.",
                "message_id": f"e2e-mcp-{uuid.uuid4().hex}",
            })
            assert started.is_error is False, started.structured_content
            session_id = str((started.structured_content or {}).get("session_id") or "")
            assert session_id, "start_agent_task must answer with the conversation's session id"

            # Registered before anything else can fail. The reaper deletes it
            # only if this test passes; asserting the registration separately is
            # the lesson from converting the browser suite — "the delete moved"
            # and "the tracker received it" are two facts, and a batch that
            # checked only the first left sessions leaking behind a green run.
            release_session(session_id)
            assert session_id in OPEN_SESSIONS
            task_id = str(((started.structured_content or {}).get("task") or {}).get("id") or "")
            assert task_id, f"start_agent_task must name its task: {started.structured_content}"

            # The task is SUBMITTED once the platform holds the message, while
            # the runtime is still working on it, so it is read until it rests.
            task: dict[str, Any] = {}
            seen_states: list[str] = []
            deadline = deadline_after(REPLY_TIMEOUT_S)
            while time.monotonic() < deadline:
                read = await session.call_tool("get_agent_task", {
                    "agent_id": agent_id, "task_id": task_id, "wait_seconds": 30,
                })
                assert read.is_error is False, read.structured_content
                task = (read.structured_content or {}).get("task") or {}
                state = str((task.get("status") or {}).get("state") or "")
                if not seen_states or seen_states[-1] != state:
                    seen_states.append(state)
                if state not in _RUNNING:
                    break

            assert seen_states and seen_states[-1] == "TASK_STATE_COMPLETED", (
                f"the task never completed in time; states={seen_states}, status={task.get('status')!r}"
            )
            # The reply has to have reached the task through the facade, not
            # merely been accepted by it: a send that returned OK and stored
            # nothing is the failure this whole journey exists to catch.
            text = "\n".join(
                str(part.get("text") or "")
                for artifact in task.get("artifacts") or []
                for part in artifact.get("parts") or []
            )
            assert "MCPOK" in text.upper(), (
                "the task completed but did not carry the requested model reply; "
                f"an empty answer must not count as success (artifacts={task.get('artifacts')!r})"
            )
            metadata = task.get("metadata") or {}
            record = recorded_input(session_id, str(metadata.get("input_id") or ""))
            assert (record["state"], record["response_id"]) == (
                "admitted", metadata.get("response_id"),
            ), f"the platform did not record the sent input as answered by that reply: {record}"


async def test_a_read_key_is_refused_the_moment_it_tries_to_spend(
    e2e_base_url: str,
    e2e_client: httpx.Client,
    issued_keys: list[str],
) -> None:
    """The scope fence, against a deployment rather than a dispatch call.

    In-process coverage proves the gate is wired into `handle_tool_call`. This
    proves the credential arrives narrowed after a real HTTP hop, through the
    identity middleware and whatever sits in front of it — the two places a
    scope can be lost between issuing a key and honouring it.
    """
    secret = _issue(e2e_client, issued_keys, name="e2e-mcp-read", scope="read")

    async with _mcp_session(e2e_base_url, secret) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # Reading is what the key is for, so this must work — a key that
            # refused everything would satisfy the refusal below on its own.
            listed = await session.call_tool("list_agent_peers", {})
            assert listed.is_error is False
            agents = (listed.structured_content or {}).get("agents") or []
            matches = [item for item in agents if item.get("agent_id") == matrix_agent_id()]
            assert len(matches) == 1, (
                "the read-scoped MCP key did not see this matrix Agent exactly once: "
                f"expected={matrix_agent_id()!r} agents={agents}"
            )
            agent_id = matches[0]["agent_id"]

            refused = await session.call_tool("start_agent_task", {
                "agent_id": agent_id, "message": "Reply with OK.", "message_id": f"e2e-mcp-{uuid.uuid4().hex}",
            })
            assert refused.is_error is True, refused.structured_content
            error = (refused.structured_content or {}).get("error") or {}
            assert error.get("code") == "MCP_TOKEN_SCOPE_INSUFFICIENT", error


async def test_a_revoked_key_stops_working_against_the_deployment(
    e2e_base_url: str,
    e2e_client: httpx.Client,
    issued_keys: list[str],
) -> None:
    """Revocation is only real if the next call over the wire is refused."""
    secret = _issue(e2e_client, issued_keys, name="e2e-mcp-revoked", scope="read")

    listed = data(e2e_client.get("/api/v1/mcp-tokens")).get("tokens") or []
    token_id = next(
        row["token_id"] for row in listed if row.get("name") == "e2e-mcp-revoked"
    )
    # The listing must never carry the secret back — asserted here because this
    # is the one test that reads the list for its own purposes anyway.
    assert all("secret" not in row for row in listed)

    async with _mcp_session(e2e_base_url, secret) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            assert (await session.call_tool("list_agent_peers", {})).is_error is False

    assert e2e_client.delete(f"/api/v1/mcp-tokens/{token_id}").status_code == 204
    issued_keys.remove("e2e-mcp-revoked")

    # A revoked key cannot even open the transport: the refusal lands on the
    # initialize POST, before any tool is named.
    with pytest.raises(Exception):
        async with _mcp_session(e2e_base_url, secret) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
