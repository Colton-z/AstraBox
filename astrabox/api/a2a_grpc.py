"""Optional TLS-only A2A binding. Each RPC authenticates independently of HTTP headers."""

from __future__ import annotations

import re
import tomllib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import grpc
from a2a.extensions.common import get_requested_extensions
from a2a.server.context import ServerCallContext
from a2a.server.request_handlers.grpc_handler import GrpcHandler, GrpcServerCallContextBuilder
from a2a.types.a2a_pb2_grpc import add_A2AServiceServicer_to_server
from fastapi import FastAPI
from starlette.exceptions import HTTPException

from astrabox.api.routes.agent_a2a import (
    A2A_RPC_PATH, AgentA2ARequestHandler, _ResolvedUser, _activated,
)
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import reset_current_user_context, set_current_user_context
from astrabox.core.service.environment_access import environment_access_scope, require_environment_access

_CURRENT: ContextVar[ServerCallContext] = ContextVar("a2a_grpc_context")
_FIELDS = {"listen", "endpoint", "http_base_url", "tls_cert", "tls_key"}


class _Context(GrpcServerCallContextBuilder):
    def build(self, context: Any) -> ServerCallContext:
        return _CURRENT.get()


class _Authenticate(grpc.aio.ServerInterceptor):
    """Resolve a scoped bearer, then bind the interface's opaque tenant to the target Agent."""

    def __init__(self, resolver: Any, http_url: str) -> None:
        self._resolver = resolver
        self._http_url = http_url

    @asynccontextmanager
    async def identity(self, request: Any, context: Any) -> AsyncIterator[None]:
        metadata = context.invocation_metadata()
        auth = [value for key, value in metadata if key == "authorization"]
        if len(auth) != 1 or not re.fullmatch(r"(?i)Bearer [!-~]+", auth[0]):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "A scoped bearer token is required")
        try:
            # No cookies, trusted identity headers, roles or caller-provided user IDs.
            user = await self._resolver.resolve({"authorization": auth[0]})
            if user is None or user.api_scopes is None:
                await context.abort(grpc.StatusCode.UNAUTHENTICATED, "A scoped bearer token is required")
            agent_id = request.tenant
            if (
                not agent_id.strip() or agent_id in (".", "..") or "/" in agent_id
                or "\\" in agent_id or len(agent_id.encode()) > 128 or not agent_id.isprintable()
            ):
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Use the tenant from the gRPC AgentInterface")
            with environment_access_scope():
                await require_environment_access(user, operation="A2A gRPC")
                request.ClearField("tenant")
                rpc_url = self._http_url + A2A_RPC_PATH.format(agent_id=quote(agent_id, safe=""))
                call = ServerCallContext(
                    user=_ResolvedUser(user),
                    state={
                        "method": "GRPC", "agent_id": agent_id, "rpc_url": rpc_url,
                        "headers": {"a2a-version": dict(metadata).get("a2a-version", "")},
                    },
                    requested_extensions=get_requested_extensions(
                        [val for key, val in metadata if key == "a2a-extensions"]
                    ),
                )
                if active := _activated(call):
                    await context.send_initial_metadata((("a2a-extensions", ", ".join(sorted(active))),))
                token = set_current_user_context(user)
                active_call = _CURRENT.set(call)
                try:
                    yield
                finally:
                    _CURRENT.reset(active_call)
                    reset_current_user_context(token)
        except (HTTPException, APIError) as exc:
            code = grpc.StatusCode.UNAUTHENTICATED if exc.status_code == 401 else grpc.StatusCode.PERMISSION_DENIED
            if exc.status_code >= 500:
                code = grpc.StatusCode.UNAVAILABLE
            await context.abort(code, "A2A access refused")

    async def intercept_service(self, continuation: Any, handler_call_details: Any) -> Any:
        handler = await continuation(handler_call_details)
        if handler is None:
            return None
        codecs = {"request_deserializer": handler.request_deserializer, "response_serializer": handler.response_serializer}

        async def unary(request: Any, context: Any) -> Any:
            async with self.identity(request, context):
                return await handler.unary_unary(request, context)

        async def stream(request: Any, context: Any) -> AsyncIterator[Any]:
            async with self.identity(request, context):
                async for event in handler.unary_stream(request, context):
                    yield event

        if handler.response_streaming:
            return grpc.unary_stream_rpc_method_handler(stream, **codecs)
        return grpc.unary_unary_rpc_method_handler(unary, **codecs)


def _configuration(path: Path) -> dict[str, str]:
    config = tomllib.loads(path.read_text(encoding="utf-8"))
    if set(config) != _FIELDS or not all(isinstance(v, str) and v.strip() for v in config.values()):
        raise ValueError("A2A gRPC requires listen, endpoint, http_base_url, tls_cert and tls_key")
    for key in ("listen", "endpoint"):
        address = config[key]
        if not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\]):[0-9]{1,5}", address):
            raise ValueError("A2A gRPC addresses must be host:port")
        if not 1 <= int(address.rsplit(":", 1)[1]) <= 65535:
            raise ValueError("Invalid gRPC port")
    base = urlsplit(config["http_base_url"])
    if base.scheme != "https" or not base.hostname or base.username is not None or base.query or base.fragment:
        raise ValueError("A2A gRPC requires a public HTTPS base URL for the Agent Card")
    return config


@asynccontextmanager
async def grpc_listener(app: FastAPI, path: Path) -> AsyncIterator[None]:
    """Advertise gRPC to scoped callers only while the authenticated listener is running."""
    config = _configuration(path)
    backend = getattr(app.state, "agent_a2a", None)
    resolver = app.state.web_identity_resolver
    if backend is None or getattr(resolver, "is_no_auth_default", False):
        raise RuntimeError("A2A gRPC requires enabled Agents and scoped bearer authentication")
    key = (path.parent / config["tls_key"]).read_bytes()
    cert = (path.parent / config["tls_cert"]).read_bytes()
    credentials = grpc.ssl_server_credentials(((key, cert),))
    auth = _Authenticate(resolver, config["http_base_url"].rstrip("/"))
    server = grpc.aio.server(
        interceptors=(auth,), options=(("grpc.so_reuseport", 0), ("grpc.max_receive_message_length", 32 * 1024 * 1024)),
    )
    add_A2AServiceServicer_to_server(GrpcHandler(AgentA2ARequestHandler(backend), _Context()), server)
    try:
        if not server.add_secure_port(config["listen"], credentials):
            raise RuntimeError("Unable to bind A2A gRPC listener")
        await server.start()
        backend.grpc_endpoint = config["endpoint"]
        yield
    finally:
        backend.grpc_endpoint = None
        await server.stop(grace=3)
