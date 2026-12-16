"""Manage rebuild credentials behind Agent authorization and receive opaque POSTs."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from astrabox.api.routes.response_envelope import ApiEnvelope
from astrabox.common.utils.api_response import success_response
from astrabox.common.utils.user_context import get_current_user_context
from astrabox.core.service.orchestrator.agent.agent_service import AgentService
from astrabox.deploy.public_path import public_url

_MANAGE = "/api/v1/agents/{agent_id}/prepared-runtime/webhooks"
_RECEIVE = "/api/v1/prewarm-webhooks/{webhook_id}"


class CreatePrewarmWebhook(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)


class PrewarmWebhook(BaseModel):
    webhook_id: str
    name: str
    url: str
    last_triggered_at: str | None = None


class IssuedPrewarmWebhook(BaseModel):
    webhook_id: str
    name: str
    url: str
    secret: str


class RevokedPrewarmWebhook(BaseModel):
    webhook_id: str


class PrewarmDelivery(BaseModel):
    status: Literal["accepted", "duplicate"]


def _with_url(request: Request, hook: dict[str, Any]) -> dict[str, Any]:
    return {**hook, "url": public_url(request, _RECEIVE.format(webhook_id=hook["webhook_id"]))}


def register_prewarm_webhook_routes(app: FastAPI, service: AgentService) -> None:
    @app.get(_MANAGE, response_model=ApiEnvelope[list[PrewarmWebhook]])
    async def list_prewarm_webhooks(request: Request, agent_id: str):
        user = await get_current_user_context(request)
        hooks = await service.list_prewarm_webhooks(user, agent_id)
        return success_response([_with_url(request, hook) for hook in hooks])

    @app.post(_MANAGE, response_model=ApiEnvelope[IssuedPrewarmWebhook])
    async def create_prewarm_webhook(
        request: Request, response: Response, agent_id: str, body: CreatePrewarmWebhook,
    ):
        """Return the new secret once. A credential can only request prewarming."""
        user = await get_current_user_context(request)
        hook = await service.create_prewarm_webhook(user, agent_id, body.name)
        response.headers["Cache-Control"] = "no-store"
        return success_response(_with_url(request, hook))

    @app.post(_MANAGE + "/{webhook_id}/rotate", response_model=ApiEnvelope[IssuedPrewarmWebhook])
    async def rotate_prewarm_webhook(
        request: Request, response: Response, agent_id: str, webhook_id: str,
    ):
        """Replace the secret immediately, keeping the URL."""
        user = await get_current_user_context(request)
        hook = await service.rotate_prewarm_webhook(user, agent_id, webhook_id)
        response.headers["Cache-Control"] = "no-store"
        return success_response(_with_url(request, hook))

    @app.delete(_MANAGE + "/{webhook_id}", response_model=ApiEnvelope[RevokedPrewarmWebhook])
    async def delete_prewarm_webhook(request: Request, agent_id: str, webhook_id: str):
        user = await get_current_user_context(request)
        await service.delete_prewarm_webhook(user, agent_id, webhook_id)
        return success_response({"webhook_id": webhook_id})

    @app.post(
        _RECEIVE, status_code=202, response_model=ApiEnvelope[PrewarmDelivery],
        openapi_extra={
            "parameters": [
                {"name": name, "in": "header", "required": False, "schema": {"type": "string"}}
                for name in (
                    "Idempotency-Key", "X-Webhook-Secret", "X-Webhook-Signature",
                    "X-Webhook-Timestamp", "X-Hub-Signature-256", "X-Gitlab-Token",
                    "X-Gitea-Signature",
                )
            ],
            "requestBody": {
                "required": False,
                "content": {"*/*": {"schema": {"type": "string", "format": "binary"}}},
            },
        },
    )
    async def trigger_prewarm_webhook(request: Request, webhook_id: str):
        """Authenticate with the hook secret or signature. The optional body is opaque.

        A successful response acknowledges the request, not completion of preparation.
        Reuse an Idempotency-Key when retrying a delivery.
        """
        return success_response(await service.trigger_prewarm_webhook(
            webhook_id, request.headers, request.stream(),
        ))
