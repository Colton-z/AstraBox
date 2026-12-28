"""Internal HTTP ``extAuthz`` endpoint consumed by AgentGateway.

Validates the optional shared gateway secret and the signed per-session MCP
capability token, enforces SSRF checks and optional per-session ``allowed_tools``
on ``tools/call``, then returns decrypted upstream headers plus dynamic target
routing headers so AgentGateway can forward to any authorized remote MCP URL
without maintaining a static target whitelist.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from astrabox.core.service.orchestrator.mcp_gateway_capability import (
    CAPABILITY_PREFIX,
    verify_mcp_gateway_capability,
)
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    MCP_GATEWAY_CAPABILITY_HEADER,
    configured_mcp_gateway_url,
)
from astrabox.core.service.orchestrator.session_mcp_credential_service import (
    SessionMCPCredentialService,
)

MCP_GATEWAY_AUTH_SECRET_ENV = "ASTRABOX_MCP_GATEWAY_AUTH_SECRET"
MCP_GATEWAY_ALLOW_PRIVATE_TARGETS_ENV = "ASTRABOX_MCP_GATEWAY_ALLOW_PRIVATE_TARGETS"
GATEWAY_SECRET_HEADER = "x-astrabox-gateway-secret"
ALLOWED_TARGETS_HEADER = "x-astrabox-allowed-targets"
ALLOWED_TOOLS_HEADER = "x-astrabox-allowed-tools"
TARGET_ADDR_HEADER = "x-astrabox-target-addr"
TARGET_HOST_HEADER = "x-astrabox-target-host"
TARGET_PATH_HEADER = "x-astrabox-target-path"
TARGET_SCHEME_HEADER = "x-astrabox-target-scheme"
UPSTREAM_HEADERS_HEADER = "x-astrabox-upstream-headers"

_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_FORBIDDEN_HOST_SUFFIXES = (".local", ".localhost", ".internal", ".cluster.local")

_registered_on: int | None = None


def _allow_private_targets() -> bool:
    return str(os.getenv(MCP_GATEWAY_ALLOW_PRIVATE_TARGETS_ENV, "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _resolve_dynamic_target(target_url: str) -> tuple[str, str, str, str] | None:
    """Validate an upstream MCP URL and return ``(addr, host, path, scheme)``.

    Blocks non-http(s) schemes and private/loopback/link-local/metadata/internal
    targets unless ``ASTRABOX_MCP_GATEWAY_ALLOW_PRIVATE_TARGETS`` is enabled.
    """
    parsed = urlparse(str(target_url or "").strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return None
    raw_host = (parsed.hostname or "").strip().lower()
    if not raw_host:
        return None

    is_ip = False
    try:
        ip_obj = ipaddress.ip_address(raw_host)
        is_ip = True
    except ValueError:
        ip_obj = None

    if not _allow_private_targets():
        if is_ip and ip_obj is not None:
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
                or (ip_obj.version == 4 and ip_obj in _CGNAT_NETWORK)
            ):
                return None
        else:
            if (
                raw_host == "localhost"
                or any(raw_host.endswith(suffix) for suffix in _FORBIDDEN_HOST_SUFFIXES)
                or "." not in raw_host
            ):
                return None

    port = parsed.port or (443 if scheme == "https" else 80)
    bracket_host = f"[{raw_host}]" if is_ip and ":" in raw_host else raw_host
    target_addr = f"{bracket_host}:{port}"
    default_port = 443 if scheme == "https" else 80
    target_host = bracket_host if port == default_port else target_addr
    path = parsed.path or "/"
    target_path = f"{path}?{parsed.query}" if parsed.query else path
    return target_addr, target_host, target_path, scheme


def _enforce_allowed_tools(
    body_bytes: bytes,
    allowed_tools: tuple[str, ...] | None,
) -> JSONResponse | None:
    """Enforce per-session ``allowed_tools`` on JSON-RPC ``tools/call`` bodies."""
    if allowed_tools is None or not body_bytes or not body_bytes.strip():
        return None
    try:
        payload = json.loads(body_bytes)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(
            {"error": "MCP tool authorization requires valid JSON-RPC body"},
            status_code=403,
        )

    messages = payload if isinstance(payload, list) else [payload]
    allowed_set = set(allowed_tools)
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("method") != "tools/call":
            continue
        params = msg.get("params")
        tool_name = params.get("name") if isinstance(params, dict) else None
        if not isinstance(tool_name, str) or not tool_name or tool_name not in allowed_set:
            return JSONResponse({"error": "MCP tool not allowed"}, status_code=403)
    return None


def _extract_capability(request: Request) -> str | None:
    explicit = str(request.headers.get(MCP_GATEWAY_CAPABILITY_HEADER) or "").strip()
    if explicit:
        return explicit
    auth = str(request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if token.startswith(CAPABILITY_PREFIX):
            return token
    return None


def register_mcp_gateway_routes(app: Any, *, service: Any | None = None) -> None:
    global _registered_on
    if _registered_on == id(app):
        return
    _registered_on = id(app)

    router = APIRouter()

    def _service() -> Any:
        return service if service is not None else SessionMCPCredentialService()

    async def _handle_ext_authz(request: Request) -> Response:
        if configured_mcp_gateway_url() is None:
            return JSONResponse({"error": "MCP gateway is not enabled"}, status_code=404)

        expected_secret = str(os.getenv(MCP_GATEWAY_AUTH_SECRET_ENV, "") or "").strip()
        if expected_secret:
            presented_secret = str(request.headers.get(GATEWAY_SECRET_HEADER) or "").strip()
            if not presented_secret or not hmac.compare_digest(presented_secret, expected_secret):
                return JSONResponse({"error": "invalid gateway secret"}, status_code=403)

        capability = _extract_capability(request)
        verified = verify_mcp_gateway_capability(capability or "")
        if verified is None:
            return JSONResponse({"error": "invalid session MCP capability"}, status_code=401)
        session_id, server_name = verified

        resolved = await _service().resolve_for_gateway(session_id, server_name)
        if resolved is None:
            return JSONResponse({"error": "session MCP target unavailable"}, status_code=401)

        dynamic_target = _resolve_dynamic_target(resolved.target_url)
        if dynamic_target is None:
            return JSONResponse({"error": "MCP target host is not allowed"}, status_code=403)
        target_addr, target_host, target_path, target_scheme = dynamic_target

        if request.method == "POST":
            denied = _enforce_allowed_tools(await request.body(), resolved.allowed_tools)
            if denied is not None:
                return denied

        upstream_headers = dict(resolved.headers)
        response_headers: dict[str, str] = {
            **upstream_headers,
            ALLOWED_TARGETS_HEADER: resolved.server_name,
            ALLOWED_TOOLS_HEADER: (
                ",".join(resolved.allowed_tools) if resolved.allowed_tools is not None else "*"
            ),
            TARGET_ADDR_HEADER: target_addr,
            TARGET_HOST_HEADER: target_host,
            TARGET_PATH_HEADER: target_path,
            TARGET_SCHEME_HEADER: target_scheme,
            UPSTREAM_HEADERS_HEADER: json.dumps(upstream_headers, separators=(",", ":")),
        }
        return Response(status_code=200, headers=response_headers)

    _responses: dict[int | str, dict[str, Any]] = {
        200: {"description": "Authorized; upstream headers, dynamic target, and allowlists are returned in response headers."},
        401: {"description": "Invalid capability token or unavailable Session."},
        403: {"description": "Invalid gateway secret, disallowed target host, or disallowed MCP tool."},
        404: {"description": "AgentGateway integration is not configured."},
    }

    @router.get(
        "/api/v1/mcp-gateway/ext-authz",
        operation_id="mcp_gateway_ext_authz_get",
        summary="Validate an AgentGateway per-session MCP capability token (GET)",
        responses=_responses,
    )
    async def mcp_gateway_ext_authz_get(request: Request) -> Response:
        return await _handle_ext_authz(request)

    @router.post(
        "/api/v1/mcp-gateway/ext-authz",
        operation_id="mcp_gateway_ext_authz_post",
        summary="Validate an AgentGateway per-session MCP capability token (POST)",
        responses=_responses,
    )
    async def mcp_gateway_ext_authz_post(request: Request) -> Response:
        return await _handle_ext_authz(request)

    app.include_router(router)


__all__ = [
    "ALLOWED_TARGETS_HEADER",
    "ALLOWED_TOOLS_HEADER",
    "GATEWAY_SECRET_HEADER",
    "MCP_GATEWAY_ALLOW_PRIVATE_TARGETS_ENV",
    "MCP_GATEWAY_AUTH_SECRET_ENV",
    "TARGET_ADDR_HEADER",
    "TARGET_HOST_HEADER",
    "TARGET_PATH_HEADER",
    "TARGET_SCHEME_HEADER",
    "UPSTREAM_HEADERS_HEADER",
    "register_mcp_gateway_routes",
]
