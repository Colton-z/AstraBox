"""A signed-in user's model accounts: link a ChatGPT account, add an Anthropic API key, list, change, remove.

Linking a ChatGPT account is OpenAI's "Sign in with ChatGPT". ``POST
/api/v1/me/model-accounts/chatgpt/authorizations`` starts a sign-in for the
loopback redirect URI the user's client listens on and answers the URL to open
in the browser; the client posts the query OpenAI redirected the browser to
``…/authorizations/{authorization_id}/callback``, and the server completes the
sign-in. ``astrabox model-account login chatgpt`` is that client.

``POST /api/v1/me/model-accounts/anthropic`` keeps an Anthropic API key the
caller gives, once Anthropic accepts it; ``PATCH`` with ``api_key`` replaces it.

``GET /api/v1/me/model-accounts/{account_id}/models`` lists the models an
account can use (``default`` with ``?vendor=`` names the caller's default
account of that vendor), for choosing an Agent's model on a RuntimeProfile that
spends the conversation owner's account.

``PATCH …/{account_id}`` with ``shared`` shares a ChatGPT account with the team
pool, or stops sharing it; ``GET /api/v1/me/model-accounts/team-pool`` answers
whether the deployment's pool is on, without which nothing can be shared.

Each route acts on the caller's own accounts only. No answer carries a token or
a key: they stay in the server's secret store
(:mod:`astrabox.core.service.model_accounts.service`).
"""

from __future__ import annotations

from typing import Any

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict

from astrabox.api.routes.response_envelope import ApiEnvelope
from astrabox.common.utils.api_response import success_response
from astrabox.common.utils.user_context import get_current_user_context
from astrabox.core.service.model_accounts.service import get_model_account_service

_registered_on: int | None = None


class StartAuthorizationRequest(BaseModel):
    """Body for starting a ChatGPT sign-in."""

    model_config = ConfigDict(extra="forbid")

    #: ``http://127.0.0.1:<port>/auth/callback``, where the client listens.
    redirect_uri: str
    #: Sign in to this linked account again instead of linking a new one.
    account_id: str | None = None


class CompleteAuthorizationRequest(BaseModel):
    """The query OpenAI redirected the browser to, as the client received it."""

    model_config = ConfigDict(extra="forbid")

    code: str | None = None
    state: str
    client_id: str | None = None
    error: str | None = None


class StartDeviceAuthorizationRequest(BaseModel):
    """Body for starting an official Codex Device Code sign-in."""

    model_config = ConfigDict(extra="forbid")

    #: Reauthorize this linked account instead of linking a new one.
    account_id: str | None = None


class ModelAccountDeviceAuthorization(BaseModel):
    """A started Codex Device Code sign-in."""

    model_config = ConfigDict(extra="allow")

    authorization_id: str
    user_code: str
    verification_url: str
    interval_seconds: int
    expires_at: str


class PollDeviceAuthorizationResponse(BaseModel):
    """Outcome of one poll against OpenAI's device authorization endpoint."""

    model_config = ConfigDict(extra="allow")

    status: str
    interval_seconds: int | None = None
    account: ModelAccount | None = None


class AddAnthropicApiKeyRequest(BaseModel):
    """Body for keeping an Anthropic API key as one of the caller's accounts."""

    model_config = ConfigDict(extra="forbid")

    api_key: str
    #: How the account is named; without one, after the key's last characters.
    label: str | None = None


class AddByokApiKeyRequest(BaseModel):
    """Body for adding a universal BYOK API key account for any supported provider."""

    model_config = ConfigDict(extra="forbid")

    #: Provider slug (e.g. ``deepseek``, ``openai``, ``gemini``, or any ``^[a-z0-9][a-z0-9_-]{0,62}$``).
    provider_type: str
    api_key: str
    #: Optional upstream OpenAI-compatible base URL; defaults to the preset when known.
    base_url: str | None = None
    #: Optional display name for the account.
    label: str | None = None
    #: Optional explicit model IDs (required when upstream does not expose ``/models``).
    models: list[str] | None = None


class UpdateModelAccountRequest(BaseModel):
    """Body for changing an account; an absent or null field is left as it is."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    #: Make the account the caller's default of its vendor.
    is_default: bool | None = None
    #: Share a ChatGPT account with the team pool (true) or stop sharing it (false).
    shared: bool | None = None
    #: Replace an Anthropic or BYOK API key account's key.
    api_key: str | None = None
    #: Replace a BYOK account's upstream base URL.
    base_url: str | None = None
    #: Replace a BYOK account's explicit model ID list.
    models: list[str] | None = None


# ── response payloads ───────────────────────────────────────────────────────
#
# The payload half of ``ApiEnvelope[...]``; the obligations that come with
# declaring a response model are documented in
# :mod:`astrabox.api.routes.response_envelope`.


class ModelAccountAuthorization(BaseModel):
    """A started sign-in: where to send the browser, and until when it can complete."""

    model_config = ConfigDict(extra="allow")

    authorization_id: str
    authorize_url: str
    expires_at: str


class ModelAccount(BaseModel):
    """One account, without its tokens or key."""

    model_config = ConfigDict(extra="allow")

    account_id: str
    #: ``chatgpt_plan``, ``anthropic_api_key``, or ``byok_api_key``.
    vendor: str
    label: str
    email: str | None
    #: ``active``, or ``sign_in_required`` once OpenAI refused renewal for good.
    status: str
    #: The caller's default account of its vendor.
    is_default: bool
    scopes: list[str]
    access_expires_at: str | None
    last_error_code: str | None
    last_error_at: str | None
    #: Whether the owner shared the account with the team pool.
    shared: bool
    #: Until when the plan usage limit OpenAI reported keeps the account from
    #: being chosen for a conversation; ``null`` when no limit holds it back.
    usage_limited_until: str | None
    #: When the pool last gave the account to another member's conversation.
    pool_last_used_at: str | None
    #: Provider slug for ``byok_api_key`` accounts (for example ``deepseek``).
    provider_type: str | None = None
    #: Upstream API base URL for ``byok_api_key`` accounts.
    base_url: str | None = None
    #: Configured or discovered model IDs for ``byok_api_key`` accounts.
    models: list[str] | None = None
    created_at: str
    updated_at: str


class ModelAccountTeamPool(BaseModel):
    """Whether the deployment's team pool of model accounts is on."""

    model_config = ConfigDict(extra="allow")

    enabled: bool


class DeletedModelAccount(BaseModel):
    """A removed account, and whether OpenAI confirmed its session ended."""

    model_config = ConfigDict(extra="allow")

    account_id: str
    #: ``null`` when the account held no refresh token to revoke.
    revocation_confirmed: bool | None


class ModelAccountModel(BaseModel):
    """One model an account can use."""

    model_config = ConfigDict(extra="allow")

    #: The value an Agent names as its ``model``: OpenAI's model slug, or Anthropic's model id.
    id: str
    display_name: str


def register_model_account_routes(app: Any) -> None:
    global _registered_on
    if _registered_on == id(app):
        return
    _registered_on = id(app)

    @app.post(
        "/api/v1/me/model-accounts/chatgpt/authorizations",
        response_model=ApiEnvelope[ModelAccountAuthorization],
        response_model_exclude_unset=True,
    )
    async def start_chatgpt_authorization(
        body: StartAuthorizationRequest, request: Request
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().start_authorization(
                user, redirect_uri=body.redirect_uri, account_id=body.account_id
            )
        )

    @app.post(
        "/api/v1/me/model-accounts/chatgpt/authorizations/{authorization_id}/callback",
        response_model=ApiEnvelope[ModelAccount],
        response_model_exclude_unset=True,
    )
    async def complete_chatgpt_authorization(
        authorization_id: str, body: CompleteAuthorizationRequest, request: Request
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().complete_authorization(
                user,
                authorization_id,
                code=body.code,
                state=body.state,
                client_id=body.client_id,
                error=body.error,
            )
        )

    @app.post(
        "/api/v1/me/model-accounts/chatgpt/device-authorizations",
        response_model=ApiEnvelope[ModelAccountDeviceAuthorization],
        response_model_exclude_unset=True,
    )
    async def start_chatgpt_device_authorization(
        request: Request,
        body: StartDeviceAuthorizationRequest | None = None,
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().start_device_authorization(
                user, account_id=body.account_id if body is not None else None
            )
        )

    @app.post(
        "/api/v1/me/model-accounts/chatgpt/device-authorizations/{authorization_id}/poll",
        response_model=ApiEnvelope[PollDeviceAuthorizationResponse],
        response_model_exclude_unset=True,
    )
    async def poll_chatgpt_device_authorization(
        authorization_id: str, request: Request
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().poll_device_authorization(user, authorization_id)
        )

    @app.post(
        "/api/v1/me/model-accounts/anthropic",
        response_model=ApiEnvelope[ModelAccount],
        response_model_exclude_unset=True,
    )
    async def add_anthropic_api_key(
        body: AddAnthropicApiKeyRequest, request: Request
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().add_api_key(
                user, api_key=body.api_key, label=body.label
            )
        )

    @app.post(
        "/api/v1/me/model-accounts/byok",
        response_model=ApiEnvelope[ModelAccount],
        response_model_exclude_unset=True,
    )
    async def add_byok_model_account(
        body: AddByokApiKeyRequest, request: Request
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().add_byok_account(
                user,
                provider_type=body.provider_type,
                api_key=body.api_key,
                base_url=body.base_url,
                label=body.label,
                models=body.models,
            )
        )

    @app.get(
        "/api/v1/me/model-accounts",
        response_model=ApiEnvelope[list[ModelAccount]],
        response_model_exclude_unset=True,
    )
    async def list_model_accounts(request: Request) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(await get_model_account_service().list_accounts(user))

    @app.get(
        "/api/v1/me/model-accounts/team-pool",
        response_model=ApiEnvelope[ModelAccountTeamPool],
        response_model_exclude_unset=True,
    )
    async def get_model_account_team_pool(request: Request) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(await get_model_account_service().team_pool(user))

    @app.get(
        "/api/v1/me/model-accounts/{account_id}/models",
        response_model=ApiEnvelope[list[ModelAccountModel]],
        response_model_exclude_unset=True,
    )
    async def list_model_account_models(
        account_id: str,
        request: Request,
        vendor: str | None = Query(
            default=None,
            description=(
                "The account's vendor, chatgpt_plan, anthropic_api_key, or byok_api_key; "
                "required with the account id default."
            ),
        ),
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().list_models(user, account_id, vendor=vendor)
        )

    @app.patch(
        "/api/v1/me/model-accounts/{account_id}",
        response_model=ApiEnvelope[ModelAccount],
        response_model_exclude_unset=True,
    )
    async def update_model_account(
        account_id: str, body: UpdateModelAccountRequest, request: Request
    ) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().update_account(
                user,
                account_id,
                label=body.label,
                is_default=body.is_default,
                shared=body.shared,
                api_key=body.api_key,
                base_url=body.base_url,
                models=body.models,
            )
        )

    @app.delete(
        "/api/v1/me/model-accounts/{account_id}",
        response_model=ApiEnvelope[DeletedModelAccount],
        response_model_exclude_unset=True,
    )
    async def delete_model_account(account_id: str, request: Request) -> dict[str, Any]:
        user = await get_current_user_context(request)
        return success_response(
            await get_model_account_service().delete_account(user, account_id)
        )


__all__ = ["register_model_account_routes"]
