"""Exercise A2A dispatch and leased webhook delivery against the Session database."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import InvalidParamsError
from fastapi import FastAPI
from sqlalchemy import func, select, update

from astrabox.api.routes.agent_a2a import create_agent_a2a_routes
from astrabox.common.utils.user_context import API_READ_SCOPE, API_WRITE_SCOPE, UserContext
from astrabox.config.settings import get_settings
from astrabox.core.service.orchestrator import service_registry
from astrabox.core.service.orchestrator.agent import a2a_delivery, a2a_push
from astrabox.core.service.orchestrator.session_runtime.feed import SessionFeed
from astrabox.persistence.sql import execute, fetch_all
from astrabox.persistence.sql.models.platform import AgentTaskPushConfig, AgentTaskReference
from astrabox.persistence.repository.input_attachment_repository import InputAttachmentRepository
from astrabox.persistence.sql.models.sessions import InputAttachment, Session
from astrabox.web.identity_middleware import WebIdentityMiddleware
from tests.unit.agents.a2a_list_tasks_test import _finish
from tests.unit.agents.start_agent_task_test import _inputs, _setup, _targets

_URL = "https://alerts.example.org:8443/tasks"
_RPC = "/api/v1/agents/target/a2a"
_CONFIG = {
    "url": _URL, "token": "test-challenge",
    "authentication": {"scheme": "Bearer", "credentials": "test-credential"},
}
_TABLE = AgentTaskPushConfig.__table__


class _Identity:
    async def resolve(self, headers):
        scopes = [API_READ_SCOPE] if "x-read" in headers else None
        if "x-write" in headers:
            scopes = [API_WRITE_SCOPE]
        return UserContext("executor", org_id=headers.get("x-org", "org"), api_scopes=scopes)


@pytest.fixture
async def client(database, monkeypatch):
    monkeypatch.setenv("ASTRABOX_VAULT_MASTER_KEY", base64.urlsafe_b64encode(b"x" * 32).decode())
    monkeypatch.setenv("ASTRABOX_SECRET_STORE", "local")
    monkeypatch.setenv("ASTRABOX_A2A_PUSH_URLS", _URL)
    monkeypatch.setenv("ASTRABOX_BACKGROUND_EXECUTION_ENABLED", "true")
    get_settings.cache_clear()
    try:
        await _setup(monkeypatch)
        service = service_registry.get_agent_a2a_service()
        service._platform._session_feed = SessionFeed()
        app = FastAPI()
        app.add_middleware(WebIdentityMiddleware, resolver=_Identity())
        app.router.routes.extend(create_agent_a2a_routes(service))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://box.test",
            headers={"A2A-Version": "1.0"},
        ) as http:
            yield http
    finally:
        get_settings.cache_clear()


def _send(config=None, mid="first"):
    options = {"returnImmediately": True}
    if config is not None:
        options["taskPushNotificationConfig"] = config
    return {
        "message": {"role": "ROLE_USER", "messageId": mid, "parts": [{"text": "private input"}]},
        "configuration": options,
    }


async def _rpc(client, method, params, *, error=None, **kwargs):
    response = await client.post(_RPC, json={
        "jsonrpc": "2.0", "id": "test", "method": method, "params": params,
    }, **kwargs)
    data = response.json()
    if error is not None:
        assert data.get("error", {}).get("code") == error, data
        return data
    assert "result" in data and "error" not in data, data
    return data["result"]


async def _due():
    await execute(update(_TABLE).values(due_at=func.now()))


async def test_capability_inline_and_four_authenticated_notification_operations(client, monkeypatch):
    card = await _rpc(client, "GetExtendedAgentCard", {})
    assert card["capabilities"]["pushNotifications"]
    for bad in [
        {"url": "https://wrong.example.org/tasks"}, {**_CONFIG, "taskId": "other"},
        {**_CONFIG, "token": "unsafe\nheader"}, {**_CONFIG, "id": "bad/id"},
        {**_CONFIG, "authentication": {"scheme": "Bearer", "credentials": "bad\r\nvalue"}},
    ]:
        await _rpc(client, "SendMessage", _send(bad), error=-32602)
    assert not await _targets()
    params = _send({**_CONFIG, "id": "inline"})
    task = (await _rpc(client, "SendMessage", params))["task"]
    assert (await _rpc(client, "SendMessage", params))["task"]["id"] == task["id"]
    assert len(await _inputs()) == 1
    task_key = {"taskId": task["id"]}
    key = {**task_key, "id": "second"}
    create = "CreateTaskPushNotificationConfig"
    result = await _rpc(client, create, {**key, **_CONFIG})
    assert result == {**key, "url": _URL, "authentication": {"scheme": "Bearer"}}
    assert await _rpc(client, create, {**key, **_CONFIG}) == result
    await _rpc(client, create, {**key, **_CONFIG, "token": "different"}, error=-32602)
    read = "GetTaskPushNotificationConfig"
    assert await _rpc(client, read, key) == result
    await _rpc(client, read, key, headers={"x-org": "other"}, error=-32001)
    page = "ListTaskPushNotificationConfigs"
    first = await _rpc(client, page, {**task_key, "pageSize": 1})
    assert [item["id"] for item in first["configs"]] == ["inline"]
    second = await _rpc(client, page, {**task_key, "pageSize": 1, "pageToken": first["nextPageToken"]})
    assert second["configs"] == [result] and not second.get("nextPageToken")
    await _rpc(client, page, {**task_key, "pageToken": "!!!"}, error=-32602)
    rows = await fetch_all(select(_TABLE))
    assert len(rows) == 2
    assert not any(secret in str(rows) for secret in ["test-challenge", "test-credential", _URL])
    await _rpc(client, "DeleteTaskPushNotificationConfig", key)
    await _rpc(client, read, key, error=-32001)
    assert len((await _rpc(client, page, task_key))["configs"]) == 1
    monkeypatch.delenv("ASTRABOX_A2A_PUSH_URLS")
    get_settings.cache_clear()
    assert not (await _rpc(client, "GetExtendedAgentCard", {}))["capabilities"].get("pushNotifications")
    await _rpc(client, page, task_key, error=-32003)
    await _rpc(client, "SendMessage", _send(_CONFIG, "disabled"), error=-32003)
    assert len(await _targets()) == 1


async def test_delivery_retries_checkpoints_and_recovers_without_leaking_input(client, monkeypatch):
    task = (await _rpc(client, "SendMessage", _send(_CONFIG)))["task"]
    service = service_registry.get_agent_a2a_service()
    first = service.push
    second = a2a_push.A2APushService(service)
    transport = AsyncMock(side_effect=[False, True, True])
    monkeypatch.setattr(a2a_push, "post_update", transport)
    assert sum(await asyncio.gather(first.scan(), second.scan())) == 1
    row, = await fetch_all(select(_TABLE))
    assert row["failures"] == 1 and row["due_at"] and not row["last_digest"]
    assert transport.await_count == 1
    await _due()
    assert await second.scan() == 1
    config, body = transport.await_args.args
    assert config.id and config.token == "test-challenge" and config.authentication.credentials == "test-credential"
    assert json.loads(body)["task"]["id"] == task["id"] and b"private input" not in body
    await _due()
    await first.scan()
    assert transport.await_count == 2
    sent, = await _inputs()
    await _finish(sent, datetime.now(timezone.utc) + timedelta(seconds=2))
    await _due()
    stale, = await first.repo.claim(1)
    assert await second.scan() == 0
    await _due()
    assert await second.scan() == 1
    assert not await first.repo.held(stale)
    assert json.loads(transport.await_args.args[1])["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert transport.await_count == 3 and not await first.scan()
    row, = await fetch_all(select(_TABLE))
    assert row["due_at"] is None and row["last_digest"] and row["failures"] == 0


async def test_deleting_a_claim_or_losing_access_stops_delivery(client, monkeypatch):
    task = (await _rpc(client, "SendMessage", _send(_CONFIG)))["task"]
    push = service_registry.get_agent_a2a_service().push
    transport = AsyncMock()
    monkeypatch.setattr(a2a_push, "post_update", transport)
    claim, = await push.repo.claim(1)
    key = {"taskId": task["id"], "id": claim["config_id"]}
    await _rpc(client, "DeleteTaskPushNotificationConfig", key)
    await _rpc(client, "CreateTaskPushNotificationConfig", {**key, **_CONFIG})
    await push._deliver(claim)
    await execute(update(Session).where(Session.session_id == task["metadata"]["session_id"]).values(deleted=True))
    await push.scan()
    transport.assert_not_awaited()
    await _rpc(client, "GetTaskPushNotificationConfig", key, error=-32001)


async def test_delivery_pins_tls_and_never_follows_redirects(client, monkeypatch):
    config = a2a.TaskPushNotificationConfig(url=_URL, token="challenge")
    config.authentication.scheme = "Bearer"
    config.authentication.credentials = "credential"
    loop = asyncio.get_running_loop()
    answers = AsyncMock(return_value=[(None, None, None, None, ("8.8.8.8", 8443))])
    monkeypatch.setattr(loop, "getaddrinfo", answers)
    requests = []

    async def record(self, request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "https://other.example.org/"}, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", record)
    assert not await a2a_delivery.post_update(config, b"{}")
    request, = requests
    assert request.url.host == "8.8.8.8" and request.url.port == 8443
    assert request.extensions["sni_hostname"] == "alerts.example.org"
    assert request.headers["host"] == "alerts.example.org:8443"
    assert request.headers["content-type"] == "application/a2a+json"
    assert request.headers["x-a2a-notification-token"] == "challenge"
    assert request.headers["authorization"] == "Bearer credential"
    for ip in ["127.0.0.1", "10.2.3.4", "169.254.169.254", "::1", "::ffff:127.0.0.1", "fe80::1"]:
        answers.return_value = [(None, None, None, None, (x, 8443)) for x in ("8.8.8.8", ip)]
        with pytest.raises(InvalidParamsError):
            await a2a_delivery.post_update(config, b"{}")
    assert len(requests) == 1


async def test_both_bindings_share_agent_card_tasks_configuration_and_read_scope(client):
    discovery = await client.get("/api/v1/agents/target/.well-known/agent-card.json")
    assert discovery.status_code == 200
    card = discovery.json()
    assert [e["protocolBinding"] for e in card["supportedInterfaces"]] == ["JSONRPC", "HTTP+JSON"]
    assert {e["protocolVersion"] for e in card["supportedInterfaces"]} == {"1.0"}
    assert {e["url"] for e in card["supportedInterfaces"]} == {"https://box.test" + _RPC}
    extended = await client.get(_RPC + "/extendedAgentCard", headers={"A2A-Version": "1.0.1"})
    assert extended.json() == card
    assert (await client.get(_RPC + "/extendedAgentCard", headers={"A2A-Version": "1.1"})).is_error
    await _rpc(client, "GetExtendedAgentCard", {}, headers={"A2A-Version": "1.1"}, error=-32009)
    await _rpc(client, "ListTasks", {"tenant": "other"}, error=-32602)
    empty = await _rpc(client, "ListTasks", {})
    assert empty == {"tasks": [], "pageSize": 50, "totalSize": 0, "nextPageToken": ""}
    sent = await client.post(_RPC + "/message:send", json=_send(), headers={"content-type": "application/a2a+json"})
    assert sent.status_code == 200 and sent.headers["content-type"].startswith("application/a2a+json")
    task = sent.json()["task"]
    assert (await _rpc(client, "SendMessage", _send()))["task"] == task
    path = f"{_RPC}/tasks/{task['id']}"
    assert (await client.get(path, headers={"x-read": "1"})).json() == task
    assert task == await _rpc(client, "GetTask", {"id": task["id"]}, headers={"x-read": "1"})
    no_write = await client.post(_RPC, json={
        "jsonrpc": "2.0", "id": "read-only", "method": "SendMessage", "params": _send(mid="denied"),
    }, headers={"x-read": "1"})
    assert no_write.status_code == 403 or "error" in no_write.json()
    assert (await client.post(_RPC + "/message:send", json=_send(mid="denied"), headers={"x-read": "1"})).status_code == 403
    assert len(await _inputs()) == 1
    assert (await client.get(path, headers={"x-org": "other"})).status_code == 404
    page = (await client.get(_RPC + "/tasks", params={
        "historyLength": "0", "contextId": task["contextId"], "includeArtifacts": "false",
    })).json()
    assert page["totalSize"] == 1 and page["nextPageToken"] == ""
    assert "history" not in page["tasks"][0] and "artifacts" not in page["tasks"][0]
    push = path + "/pushNotificationConfigs"
    saved = (await client.post(push, json=_CONFIG)).json()
    assert saved["taskId"] == task["id"] and saved["id"]
    assert (await client.get(push)).json()["configs"] == [saved]
    key = push + "/" + saved["id"]
    assert (await client.get(key)).json() == saved
    assert (await client.delete(key)).is_success and (await client.get(key)).status_code == 404
    assert (await client.post(path + ":cancel", json={})).json()["id"] == task["id"]
    # The Assistant ingress must verify its own capability on every SDK binding.
    other = "/api/v1/assistant-a2a/not-a-binding/agents/target"
    for method, endpoint in [("GET", "/tasks"), ("POST", "/message:send"), ("GET", "/extendedAgentCard")]:
        assert (await client.request(method, other + endpoint)).status_code == 401
    assert (await client.get("/tenant" + _RPC + "/tasks")).status_code == 404


async def test_assistant_binding_rechecks_environment_for_all_transports(client, monkeypatch):
    from astrabox.api.routes import agent_a2a
    from astrabox.core.service import environment_access

    resolve = AsyncMock(return_value=UserContext("executor", org_id="org"))
    monkeypatch.setattr(agent_a2a, "resolve_assistant_a2a_user", resolve)
    access = AsyncMock(return_value=True)
    monkeypatch.setattr(environment_access, "can_enter_environment", access)
    path = "/api/v1/assistant-a2a/binding/agents/target"
    card = await client.get(path + "/.well-known/agent-card.json")
    assert card.status_code == 200 and "workspace" in card.json()["securitySchemes"]
    access.return_value = False
    for method, suffix in [("GET", "/.well-known/agent-card.json"), ("POST", ""), ("GET", "/tasks")]:
        assert (await client.request(method, path + suffix)).status_code == 403
    assert access.await_count == 4 and not await _inputs()


async def test_stream_replay_first_snapshot_and_terminal_subscription_errors(client):
    task = (await _rpc(client, "SendMessage", _send()))["task"]
    sent, = await _inputs()
    await _finish(sent, datetime.now(timezone.utc) + timedelta(seconds=1))
    one = await client.post(_RPC + "/message:stream", json=_send(), headers={"x-write": "1"})
    assert one.headers["content-type"].startswith("text/event-stream")
    event, = [json.loads(line[5:]) for line in one.text.splitlines() if line.startswith("data:")]
    assert event["task"]["id"] == task["id"]
    assert event["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    again = await client.post(_RPC, json={
        "jsonrpc": "2.0", "id": "stream", "method": "SendStreamingMessage", "params": _send(),
    })
    result, = [json.loads(line[5:])["result"] for line in again.text.splitlines() if line.startswith("data:")]
    assert result == event and len(await _inputs()) == 1
    assert (await client.post(_RPC + "/tasks/" + task["id"] + ":subscribe")).is_error
    await _rpc(client, "SubscribeToTask", {"id": task["id"]}, error=-32004)
    await _rpc(client, "CancelTask", {"id": task["id"]}, error=-32002)


async def test_mixed_parts_do_not_duplicate_raw_bytes_on_retry_or_leak_internal_context(client):
    params = _send()
    value = b"testfile"
    raw = {"filename": "../demo.bin", "mediaType": "application/octet-stream", "raw": base64.b64encode(value).decode()}
    typed = {"data": {"year": 2026}, "mediaType": "application/json", "metadata": {"format": "year"}}
    link = {"url": "https://example.org/manual", "filename": "manual"}
    params["metadata"] = {"tracking": "job-42", "session_id": "another"}
    params["message"]["metadata"] = {"customer": "test"}
    params["message"]["parts"].extend([typed, link, raw, raw])
    results = await asyncio.gather(*[_rpc(client, "SendMessage", params) for _ in range(3)])
    task = results[0]["task"]
    assert all(item["task"]["id"] == task["id"] for item in results)
    assert task["metadata"]["session_id"] != "another" and task["metadata"]["request"] == params["metadata"]
    message, = task["history"]
    assert message["metadata"] == params["message"]["metadata"]
    assert message["parts"][1:3] == [typed, link]
    assert [p["filename"] for p in message["parts"][3:]] == ["demo.bin", "demo (2).bin"]
    assert all("/files/download?path=" in p["url"] for p in message["parts"][3:])
    assert (await _rpc(client, "GetTask", {"id": task["id"]}))["history"] == [message]
    files = await fetch_all(select(InputAttachment.__table__))
    sent, = await _inputs()
    assert len(files) == 2 and all(f["input_id"] == sent["input_id"] for f in files)
    repo = InputAttachmentRepository()
    assert [await repo.read_all(f["attachment_id"]) for f in files] == [value, value]
    # The reader names the files' workspace paths when it delivers the input; the stored words are the sender's.
    assert link["url"] in sent["content"] and "uploads/" not in sent["content"]
    assert raw["raw"] not in str(await fetch_all(select(AgentTaskReference.__table__)))
    params["metadata"]["tracking"] = "changed"
    await _rpc(client, "SendMessage", params, error=-32602)


async def test_invalid_mixed_parts_fail_before_work_and_interrupted_staging_is_reclaimed(client, monkeypatch):
    raw = {"raw": base64.b64encode(b"hi").decode(), "filename": "hi"}
    for part, error in [
        ({"url": "file:///forbidden"}, -32602), ({"url": "https://u:p@example.org"}, -32602),
        ({**raw, "mediaType": "image/png"}, -32005), ({"raw": ""}, -32602),
        ({"data": {"k": ["\x00"]}}, -32602), ({"text": "ok", "metadata": {"\x00": "value"}}, -32602),
    ]:
        params = _send()
        params["message"]["parts"] = [part]
        await _rpc(client, "SendMessage", params, error=error)
    assert not await _targets()
    service = service_registry.get_agent_a2a_service()
    monkeypatch.setattr(service._platform.session_runtime, "send_as", AsyncMock(side_effect=asyncio.CancelledError))
    params = _send()
    params["message"]["parts"].append(raw)
    with pytest.raises(asyncio.CancelledError):
        await _rpc(client, "SendMessage", params)
    assert not await fetch_all(select(InputAttachment.__table__))


@pytest.mark.parametrize("binding", ["jsonrpc", "http"])
async def test_official_client_round_trip_from_discovery_through_webhook_and_final_stream(client, binding):
    from a2a.client.transports.jsonrpc import JsonRpcTransport
    from a2a.client.transports.rest import RestTransport
    from google.protobuf.json_format import ParseDict

    response = await client.get("/api/v1/agents/target/.well-known/agent-card.json")
    card = ParseDict(response.json(), a2a.AgentCard())
    transport = JsonRpcTransport if binding == "jsonrpc" else RestTransport
    url = card.supported_interfaces[0 if binding == "jsonrpc" else 1].url
    peer = transport(client, card, url, is_shared_httpx=True)
    try:
        assert await peer.get_extended_agent_card(a2a.GetExtendedAgentCardRequest()) == card
        request = ParseDict(_send(), a2a.SendMessageRequest())
        task = (await peer.send_message(request)).task
        assert task == await peer.get_task(a2a.GetTaskRequest(id=task.id))
        page = await peer.list_tasks(a2a.ListTasksRequest(context_id=task.context_id, page_size=1))
        assert list(page.tasks) == [task]
        hook = await peer.create_task_push_notification_config(a2a.TaskPushNotificationConfig(
            task_id=task.id, url=_URL,
        ))
        key = {"task_id": task.id, "id": hook.id}
        assert hook == await peer.get_task_push_notification_config(a2a.GetTaskPushNotificationConfigRequest(**key))
        configs = await peer.list_task_push_notification_configs(
            a2a.ListTaskPushNotificationConfigsRequest(task_id=task.id)
        )
        assert list(configs.configs) == [hook]
        await peer.delete_task_push_notification_config(a2a.DeleteTaskPushNotificationConfigRequest(**key))
        assert (await peer.cancel_task(a2a.CancelTaskRequest(id=task.id))).id == task.id
        sent, = await _inputs()
        await _finish(sent, datetime.now(timezone.utc) + timedelta(seconds=1))
        events = [event async for event in peer.send_message_streaming(request)]
        assert len(events) == 1 and events[0].task.status.state == a2a.TASK_STATE_COMPLETED
    finally:
        await peer.close()
