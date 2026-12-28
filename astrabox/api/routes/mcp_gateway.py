"""Internal HTTP ``extAuthz`` endpoint consumed by AgentGateway.

Validates the optional shared gateway secret and the signed per-session MCP
capability token, then returns decrypted upstream headers plus target/tool
allowlist headers for AgentGateway to inject and enforce outside the sandbox.
"""

from __future__ import annotations

import hmac
import os
from typing import Any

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
GATEWAY_SECRET_HEADER = "x-astrabox-gateway-secret"
ALLOWED_TARGETS_HEADER = "x-astrabox-allowed-targets"
ALLOWED_TOOLS_HEADER = "x-astrabox-allowed-tools"

_registered_on: int | None = None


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

        response_headers: dict[str, str] = {
            **dict(resolved.headers),
            ALLOWED_TARGETS_HEADER: resolved.server_name,
            ALLOWED_TOOLS_HEADER: (
                ",".join(resolved.allowed_tools) if resolved.allowed_tools is not None else "*"
            ),
        }
        return Response(status_code=200, headers=response_headers)

    _responses: dict[int | str, dict[str, Any]] = {
        200: {"description": "Authorized; upstream headers and allowlists are returned in response headers."},
        401: {"description": "Invalid capability token or unavailable Session."},
        403: {"description": "Missing or invalid gateway shared secret."},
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
    "MCP_GATEWAY_AUTH_SECRET_ENV",
    "register_mcp_gateway_routes",
]
