"""Caller-scoped remote MCP credential routes for Sessions.

Callers bind, list metadata for, and revoke short-lived credentials attached to
a single Session and one remote HTTP/SSE MCP server declared on its Agent.
Secret header values are write-only and never returned in any response.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from astrabox.api.routes._shared import _resolve_user
from astrabox.api.routes.response_envelope import ApiEnvelope
from astrabox.common.utils.api_response import success_response
from astrabox.core.service.orchestrator.session_mcp_credential_service import (
    SessionMCPCredentialService,
)

_registered_on: int | None = None


class StaticBearerAuth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["static_bearer"]
    token: str = Field(min_length=1)


class StaticHeaderAuth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["mcp_static_header"]
    header_name: str = Field(min_length=1)
    value: str = Field(min_length=1)


class MultiHeaderAuth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["headers"]
    headers: dict[str, str] = Field(min_length=1)


class SessionMCPCredentialUpsert(BaseModel):
    """Request body for binding or rotating a Session MCP credential."""

    model_config = ConfigDict(extra="forbid")

    auth: StaticBearerAuth | StaticHeaderAuth | MultiHeaderAuth
    allowed_tools: list[str] | None = None
    expires_at: str | None = None


class SessionMCPCredential(BaseModel):
    """Non-secret metadata for a Session-scoped MCP credential."""

    model_config = ConfigDict(extra="forbid")

    credential_id: str
    session_id: str
    server_name: str
    target_url: str
    auth_type: str
    header_names: list[str]
    allowed_tools: list[str] | None = None
    expires_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class SessionMCPCredentialList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credentials: list[SessionMCPCredential]


def register_session_mcp_credential_routes(app: Any, *, service: Any | None = None) -> None:
    global _registered_on
    if _registered_on == id(app):
        return
    _registered_on = id(app)

    router = APIRouter()

    def _service() -> Any:
        return service if service is not None else SessionMCPCredentialService()

    @router.put(
        "/api/v1/sessions/{session_id}/mcp-credentials/{server_name}",
        response_model=ApiEnvelope[SessionMCPCredential],
        response_model_exclude_unset=True,
    )
    async def bind_session_mcp_credential(
        session_id: str,
        server_name: str,
        request: Request,
        payload: SessionMCPCredentialUpsert = Body(...),
    ) -> dict[str, Any]:
        user = await _resolve_user(request)
        saved = await _service().bind(
            user,
            session_id,
            server_name,
            auth=payload.auth.model_dump(),
            allowed_tools=payload.allowed_tools,
            expires_at=payload.expires_at,
        )
        return success_response(saved)

    @router.get(
        "/api/v1/sessions/{session_id}/mcp-credentials",
        response_model=ApiEnvelope[SessionMCPCredentialList],
        response_model_exclude_unset=True,
    )
    async def list_session_mcp_credentials(
        session_id: str,
        request: Request,
    ) -> dict[str, Any]:
        user = await _resolve_user(request)
        return success_response(
            {"credentials": await _service().list_for_session(user, session_id)}
        )

    @router.delete(
        "/api/v1/sessions/{session_id}/mcp-credentials/{server_name}",
        status_code=204,
    )
    async def revoke_session_mcp_credential(
        session_id: str,
        server_name: str,
        request: Request,
    ) -> Response:
        user = await _resolve_user(request)
        await _service().revoke(user, session_id, server_name)
        return Response(status_code=204)

    app.include_router(router)


__all__ = [
    "SessionMCPCredential",
    "SessionMCPCredentialList",
    "SessionMCPCredentialUpsert",
    "register_session_mcp_credential_routes",
]
