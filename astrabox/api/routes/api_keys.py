"""Management routes for personal scoped API keys.

Three operations: issue a key, list the caller's keys, revoke one. The secret
is returned once on issuance and never stored in plaintext or echoed on reads.
Keys themselves cannot manage keys: callers must authenticate interactively as
themselves to issue, list, or revoke API keys.
"""

from __future__ import annotations

from typing import Any

from fastapi import Body, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from astrabox.api.documentation import request_body
from astrabox.api.routes.request_schemas import API_KEY
from astrabox.api.routes.response_envelope import ApiEnvelope
from astrabox.common.utils.api_response import success_response
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import get_current_user_context
from astrabox.core.service.orchestrator.api_key_service import APIKeyService

_registered_on: int | None = None


class APIKey(BaseModel):
    """One issued API key as ``api_key_service.public_view`` renders it.

    No ``secret`` field exists here: the secret appears only on issuance.
    """

    model_config = ConfigDict(extra="allow")

    key_id: str
    name: str
    key_prefix: str
    scopes: list[str]
    expires_at: str | None
    created_at: str | None
    last_used_at: str | None


class IssuedAPIKey(APIKey):
    """Issuance response — the only place the plaintext secret is returned."""

    secret: str


class APIKeyList(BaseModel):
    """Every API key owned by the calling user."""

    model_config = ConfigDict(extra="allow")

    keys: list[APIKey]


def register_api_key_routes(app: Any, *, service: Any | None = None) -> None:
    global _registered_on
    if _registered_on == id(app):
        return
    _registered_on = id(app)

    key_service = service or APIKeyService()

    @app.post(
        "/api/v1/api-keys",
        status_code=201,
        response_model=ApiEnvelope[IssuedAPIKey],
        response_model_exclude_unset=True,
        openapi_extra=request_body(API_KEY, required=True),
    )
    async def issue_api_key(
        request: Request,
        payload: dict[str, Any] = Body(default_factory=dict),
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        raw_days = payload.get("expires_in_days")
        if raw_days is not None and (isinstance(raw_days, bool) or not isinstance(raw_days, int)):
            raise APIError(
                code="INVALID_REQUEST",
                message="expires_in_days must be a positive integer",
                status_code=400,
            )
        issued = await key_service.issue(
            user,
            name=str(payload.get("name") or ""),
            scopes=payload.get("scopes"),
            expires_in_days=raw_days,
        )
        return success_response(issued)

    @app.get(
        "/api/v1/api-keys",
        response_model=ApiEnvelope[APIKeyList],
        response_model_exclude_unset=True,
    )
    async def list_api_keys(request: Request) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response({"keys": await key_service.list(user)})

    @app.delete("/api/v1/api-keys/{key_id}", status_code=204)
    async def revoke_api_key(request: Request, key_id: str) -> Response:
        user = await get_current_user_context(request)
        await key_service.revoke(user, key_id)
        return Response(status_code=204)


__all__ = ["register_api_key_routes"]
