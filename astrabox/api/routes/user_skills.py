"""Self-serve API for personal reusable Git Skills."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from astrabox.api.routes.response_envelope import ApiEnvelope
from astrabox.common.utils.api_response import success_response
from astrabox.common.utils.user_context import get_current_user_context
from astrabox.core.service.orchestrator.user_skill_service import UserSkillService

_registered_on: int | None = None


class CreateUserSkillRequest(BaseModel):
    """Request body for saving a personal reusable Git Skill."""

    model_config = ConfigDict(extra="forbid")

    source: str
    name: str | None = None
    description: str | None = None


class UpdateUserSkillRequest(BaseModel):
    """Request body for updating a personal reusable Git Skill."""

    model_config = ConfigDict(extra="forbid")

    source: str | None = None
    name: str | None = None
    description: str | None = None


class UserSkillView(BaseModel):
    """One personal Git Skill owned by the signed-in user."""

    model_config = ConfigDict(extra="forbid")

    skill_id: str
    name: str
    source: str
    description: str | None = None
    created_at: str
    updated_at: str


class UserSkillList(BaseModel):
    """All personal reusable Git Skills owned by the signed-in user."""

    model_config = ConfigDict(extra="forbid")

    skills: list[UserSkillView]


def register_user_skill_routes(
    app: Any,
    *,
    service: UserSkillService | None = None,
) -> None:
    global _registered_on
    if _registered_on == id(app):
        return
    _registered_on = id(app)

    skill_service = service if service is not None else UserSkillService()

    @app.get(
        "/api/v1/me/skills",
        response_model=ApiEnvelope[UserSkillList],
        response_model_exclude_unset=True,
    )
    async def list_my_skills(request: Request):
        user = await get_current_user_context(request)
        return success_response({"skills": await skill_service.list_skills(user)})

    @app.post(
        "/api/v1/me/skills",
        response_model=ApiEnvelope[UserSkillView],
        response_model_exclude_unset=True,
        status_code=201,
    )
    async def create_my_skill(request: Request, body: CreateUserSkillRequest):
        user = await get_current_user_context(request)
        return success_response(
            await skill_service.create_skill(
                user,
                source=body.source,
                name=body.name,
                description=body.description,
            )
        )

    @app.patch(
        "/api/v1/me/skills/{skill_id}",
        response_model=ApiEnvelope[UserSkillView],
        response_model_exclude_unset=True,
    )
    async def update_my_skill(
        skill_id: str, request: Request, body: UpdateUserSkillRequest
    ):
        user = await get_current_user_context(request)
        updates = body.model_dump(exclude_unset=True)
        return success_response(
            await skill_service.update_skill(user, skill_id, updates)
        )

    @app.delete("/api/v1/me/skills/{skill_id}", status_code=204)
    async def delete_my_skill(skill_id: str, request: Request):
        user = await get_current_user_context(request)
        await skill_service.delete_skill(user, skill_id)
        return Response(status_code=204)


__all__ = ["register_user_skill_routes"]
