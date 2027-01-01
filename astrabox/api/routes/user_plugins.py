"""Self-serve API for personal reusable engine-native Git Plugins."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from astrabox.api.routes.response_envelope import ApiEnvelope
from astrabox.common.utils.api_response import success_response
from astrabox.common.utils.user_context import get_current_user_context
from astrabox.core.service.orchestrator.user_plugin_service import UserPluginService

_registered_on: int | None = None


class CreateUserPluginRequest(BaseModel):
    """Request body for saving a personal reusable Git Plugin."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    url: str
    name: str | None = None
    protocol: str = "https"
    branch: str | None = None
    depth: int | None = 1
    paths: list[str] | None = None
    description: str | None = None


class UpdateUserPluginRequest(BaseModel):
    """Request body for updating a personal reusable Git Plugin."""

    model_config = ConfigDict(extra="forbid")

    kind: str | None = None
    url: str | None = None
    name: str | None = None
    protocol: str | None = None
    branch: str | None = None
    depth: int | None = None
    paths: list[str] | None = None
    description: str | None = None


class UserPluginView(BaseModel):
    """One personal Git Plugin owned by the signed-in user."""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    name: str
    kind: str
    url: str
    protocol: str
    branch: str | None = None
    depth: int | None = None
    paths: list[str]
    description: str | None = None
    created_at: str
    updated_at: str


class UserPluginList(BaseModel):
    """All personal reusable Git Plugins owned by the signed-in user."""

    model_config = ConfigDict(extra="forbid")

    plugins: list[UserPluginView]


def register_user_plugin_routes(
    app: Any,
    *,
    service: UserPluginService | None = None,
) -> None:
    global _registered_on
    if _registered_on == id(app):
        return
    _registered_on = id(app)

    plugin_service = service if service is not None else UserPluginService()

    @app.get(
        "/api/v1/me/plugins",
        response_model=ApiEnvelope[UserPluginList],
        response_model_exclude_unset=True,
    )
    async def list_my_plugins(request: Request):
        user = await get_current_user_context(request)
        return success_response({"plugins": await plugin_service.list_plugins(user)})

    @app.post(
        "/api/v1/me/plugins",
        response_model=ApiEnvelope[UserPluginView],
        response_model_exclude_unset=True,
        status_code=201,
    )
    async def create_my_plugin(request: Request, body: CreateUserPluginRequest):
        user = await get_current_user_context(request)
        return success_response(
            await plugin_service.create_plugin(
                user,
                kind=body.kind,
                url=body.url,
                name=body.name,
                protocol=body.protocol,
                branch=body.branch,
                depth=body.depth,
                paths=body.paths,
                description=body.description,
            )
        )

    @app.patch(
        "/api/v1/me/plugins/{plugin_id}",
        response_model=ApiEnvelope[UserPluginView],
        response_model_exclude_unset=True,
    )
    async def update_my_plugin(
        plugin_id: str, request: Request, body: UpdateUserPluginRequest
    ):
        user = await get_current_user_context(request)
        updates = body.model_dump(exclude_unset=True)
        return success_response(
            await plugin_service.update_plugin(user, plugin_id, updates)
        )

    @app.delete("/api/v1/me/plugins/{plugin_id}", status_code=204)
    async def delete_my_plugin(plugin_id: str, request: Request):
        user = await get_current_user_context(request)
        await plugin_service.delete_plugin(user, plugin_id)
        return Response(status_code=204)


__all__ = ["register_user_plugin_routes"]
