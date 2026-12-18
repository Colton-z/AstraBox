"""Actual loopback TLS for the three A2A bindings and the HTTPS notification sender."""

from __future__ import annotations

import asyncio
import json
import ssl
from datetime import datetime, timedelta, timezone

import grpc
import pytest
from a2a.types import a2a_pb2 as p
from a2a.types.a2a_pb2_grpc import A2AServiceStub
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI

from astrabox.api.a2a_grpc import grpc_listener
from astrabox.cli import main
from astrabox.common.utils.user_context import API_READ_SCOPE, API_WRITE_SCOPE, UserContext
from astrabox.config.settings import get_settings
from astrabox.core.service.orchestrator import service_registry
from astrabox.core.service.orchestrator.agent import a2a_delivery
from tests.unit.agents.a2a_list_tasks_test import _finish
from tests.unit.agents.a2a_notifications_test import _rpc, _send, client  # noqa: F401
from tests.unit.agents.start_agent_task_test import _inputs


@pytest.fixture
def tls(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(hours=1)).add_extension(x509.SubjectAlternativeName([
            x509.DNSName("localhost"), x509.DNSName("alerts.example.org"),
        ]), critical=False).sign(key, hashes.SHA256())
    )
    (tmp_path / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    (tmp_path / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return tmp_path


class _Resolver:
    async def resolve(self, headers):
        assert set(headers) == {"authorization"}
        if headers["authorization"] not in {"Bearer both", "Bearer read"}:
            return None
        scopes = [API_READ_SCOPE]
        if headers["authorization"] == "Bearer both":
            scopes.append(API_WRITE_SCOPE)
        return UserContext("executor", org_id="org", api_scopes=scopes)


async def test_grpc_tls_operations_scopes_and_interop(client, tls, unused_tcp_port, monkeypatch, capsys):
    app = FastAPI()
    app.state.agent_a2a = service_registry.get_agent_a2a_service()
    app.state.web_identity_resolver = _Resolver()
    target = f"localhost:{unused_tcp_port}"
    config = tls / "listener.toml"
    config.write_text(
        f'listen="127.0.0.1:{unused_tcp_port}"\nendpoint="{target}"\nhttp_base_url="https://box.test"\n'
        'tls_cert="cert.pem"\ntls_key="key.pem"\n',
    )
    ca = tls / "cert.pem"
    creds = grpc.ssl_channel_credentials(ca.read_bytes())
    headers = (("authorization", "Bearer both"), ("a2a-version", "1.0"), ("x-forwarded-user", "not-applied"))
    read = (("authorization", "Bearer read"), ("a2a-version", "1.0"))
    async with grpc_listener(app, config), grpc.aio.secure_channel(target, creds) as channel:
        stub = A2AServiceStub(channel)
        req = p.GetExtendedAgentCardRequest(tenant="target")
        for metadata, error in [
            ((), grpc.StatusCode.UNAUTHENTICATED),
            ((("authorization", "Bearer wrong"),), grpc.StatusCode.UNAUTHENTICATED),
            ((("authorization", "Bearer both"), ("a2a-version", "1.1")), grpc.StatusCode.FAILED_PRECONDITION),
        ]:
            with pytest.raises(grpc.aio.AioRpcError) as rejected:
                await stub.GetExtendedAgentCard(req, metadata=metadata, timeout=6)
            assert rejected.value.code() == error
        card = await stub.GetExtendedAgentCard(req, metadata=read)
        assert {entry.protocol_binding for entry in card.supported_interfaces} == {"JSONRPC", "HTTP+JSON", "GRPC"}
        interface = card.supported_interfaces[-1]
        assert interface.url == target and interface.tenant == "target"
        assert card.security_schemes["api"].http_auth_security_scheme.scheme == "Bearer"
        with pytest.raises(grpc.aio.AioRpcError) as missing:
            await stub.ListTasks(p.ListTasksRequest(), metadata=read)
        assert missing.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        msg = p.SendMessageRequest(
            tenant="target",
            message=p.Message(role=p.ROLE_USER, message_id="first", parts=[p.Part(text="private input")]),
            configuration=p.SendMessageConfiguration(return_immediately=True),
        )
        with pytest.raises(grpc.aio.AioRpcError) as denied:
            await stub.SendMessage(msg, metadata=read)
        assert denied.value.code() == grpc.StatusCode.PERMISSION_DENIED and not await _inputs()
        task = (await stub.SendMessage(msg, metadata=headers)).task
        assert task.id == (await _rpc(client, "SendMessage", _send()))["task"]["id"]
        assert await stub.GetTask(p.GetTaskRequest(tenant="target", id=task.id), metadata=read) == task
        assert list((await stub.ListTasks(p.ListTasksRequest(tenant="target"), metadata=read)).tasks) == [task]
        hook = await stub.CreateTaskPushNotificationConfig(p.TaskPushNotificationConfig(
            tenant="target", task_id=task.id, url="https://alerts.example.org:8443/tasks",
        ), metadata=headers)
        key = {"tenant": "target", "task_id": task.id, "id": hook.id}
        assert await stub.GetTaskPushNotificationConfig(p.GetTaskPushNotificationConfigRequest(**key), metadata=read) == hook
        configs = await stub.ListTaskPushNotificationConfigs(
            p.ListTaskPushNotificationConfigsRequest(tenant="target", task_id=task.id), metadata=read,
        )
        assert list(configs.configs) == [hook]
        await stub.DeleteTaskPushNotificationConfig(p.DeleteTaskPushNotificationConfigRequest(**key), metadata=headers)
        subscription = stub.SubscribeToTask(p.SubscribeToTaskRequest(tenant="target", id=task.id), metadata=read)
        assert (await subscription.read()).task.id == task.id
        subscription.cancel()
        assert (await stub.CancelTask(p.CancelTaskRequest(tenant="target", id=task.id), metadata=headers)).id == task.id
        sent, = await _inputs()
        await _finish(sent, datetime.now(timezone.utc) + timedelta(seconds=1))
        events = [event async for event in stub.SendStreamingMessage(msg, metadata=headers)]
        assert len(events) == 1 and events[0].task.status.state == p.TASK_STATE_COMPLETED
        monkeypatch.setenv("ASTRABOX_TOKEN", "both")
        capsys.readouterr()
        code = await asyncio.to_thread(main, [
            "agent", "task", "get", "target", task.id, "--binding", "grpc",
            "--grpc-target", target, "--grpc-ca", str(ca), "-o", "json",
        ])
        captured = capsys.readouterr()
        assert code == 0, captured.err
        assert json.loads(captured.out)["task"]["id"] == task.id
    assert app.state.agent_a2a.grpc_endpoint is None


async def test_delivery_over_tls_to_temporary_receiver(client, tls, monkeypatch):
    received = []

    async def receive(reader, writer):
        request = await reader.readuntil(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in request.decode().split("\r\n")[1:] if line)
        body = await reader.readexactly(int(headers["Content-Length"]))
        received.append((headers, json.loads(body)))
        writer.write(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tls / "cert.pem", tls / "key.pem")

    async def loopback(url):
        assert url.host == "alerts.example.org"
        return "127.0.0.1"

    async with await asyncio.start_server(receive, "127.0.0.1", 0, ssl=ctx) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"https://alerts.example.org:{port}/tasks"
        monkeypatch.setenv("ASTRABOX_A2A_PUSH_URLS", url)
        monkeypatch.setenv("SSL_CERT_FILE", str(tls / "cert.pem"))
        # Substitute only address resolution. The transport, TLS name validation,
        # HTTP, dispatch, credentials, database and acknowledgment are all live.
        monkeypatch.setattr(a2a_delivery, "_resolve", loopback)
        get_settings.cache_clear()
        config = {"url": url, "token": "proof", "authentication": {"scheme": "Bearer", "credentials": "test"}}
        task = (await _rpc(client, "SendMessage", _send(config)))["task"]
        assert await service_registry.get_agent_a2a_service().push.scan() == 1
        (headers, body), = received
        assert headers["Host"] == f"alerts.example.org:{port}"
        assert headers["Authorization"] == "Bearer test"
        assert headers["X-A2A-Notification-Token"] == "proof"
        assert headers["Content-Type"] == "application/a2a+json"
        assert body["task"]["id"] == task["id"]
