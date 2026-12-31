"""Universal BYOK model endpoint provider backed by each user's stored API keys.

Supports ``claude_code``, ``codex``, ``pi``, and ``hermes`` engines. When the
account has gateway routes registered (LiteLLM Proxy configured), traffic goes
through the platform gateway using the account's scoped virtual key and
``byok/<account_id>/<model>`` model alias. Otherwise, it falls back directly to
the account's configured OpenAI-compatible ``base_url`` with its stored API key
injected at the egress boundary.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Literal

from astrabox.common.utils.errors import APIError
from astrabox.core.service.model_accounts.byok import parse_byok_model_ref
from astrabox.seams.model import (
    ModelEndpoint,
    ModelEndpointProvider,
    ModelRequestContext,
    ResolvedModelAccess,
    default_model_endpoint_name,
    model_endpoint_for_name,
    register_model_endpoint,
)


def _server_endpoint(settings: Any) -> ModelEndpoint:
    return model_endpoint_for_name(default_model_endpoint_name()).server_endpoint(
        settings=settings
    )


class UserByokModelEndpointProvider(ModelEndpointProvider):
    """Send a conversation's model requests using its owner's BYOK API key account."""

    name = "user_byok"
    credential_owner: Literal["deployment", "session_owner", "sandbox"] = "session_owner"
    engine_kinds = frozenset()

    def resolve(self, *, requested: ModelEndpoint, settings: Any = None) -> ModelEndpoint:
        _ = settings
        return ModelEndpoint(
            base_url=requested.base_url,
            api_key=None,
            model_name=requested.model_name,
            credential_kind="bearer",
        )

    def server_endpoint(self, *, settings: Any = None) -> ModelEndpoint:
        return _server_endpoint(settings)

    async def _resolve_token(self, context: ModelRequestContext, *, model_name: str | None) -> Any:
        from astrabox.core.service.model_accounts.service import (
            VENDOR_BYOK_API_KEY,
            get_model_account_service,
        )

        user_id = str(context.user_id or "").strip()
        if not user_id:
            raise APIError(
                code="MODEL_ACCOUNT_REQUIRED",
                message=(
                    "this conversation has no owner whose BYOK API key it could use; "
                    "a user_byok RuntimeProfile runs conversations a signed-in user starts"
                ),
                status_code=409,
            )
        account_id = str(context.account_id or "").strip() or None
        parsed_ref = parse_byok_model_ref(model_name)
        if parsed_ref is not None:
            # Explicit byok/<account_id>/<model> always targets that BYOK account,
            # even if the Agent template binds a different provider's account_id.
            account_id = parsed_ref[0]
        return await get_model_account_service().conversation_token(
            user_id=user_id,
            vendor=VENDOR_BYOK_API_KEY,
            account_id=account_id,
            session_id=str(context.conversation_id or "").strip() or None,
            keep=context.keep_account,
            model_name=model_name,
        )

    async def ensure_session_credential(self, *, context: ModelRequestContext) -> str | None:
        return str((await self._resolve_token(context, model_name=None)).access_token)

    async def resolve_session_access(
        self,
        access: ResolvedModelAccess,
        *,
        context: ModelRequestContext,
    ) -> ResolvedModelAccess:
        token = await self._resolve_token(context, model_name=access.model_name)
        extra_headers = dict(getattr(token, "extra_headers", None) or {})
        base_url = getattr(token, "base_url", None) or access.base_url
        model_name = getattr(token, "model_name", None) or access.model_name
        return dataclasses.replace(
            access,
            credential=str(token.access_token),
            base_url=base_url,
            model_name=model_name,
            credential_kind="bearer",
            endpoint_provider=self.name,
            extra_headers=extra_headers,
        )


register_model_endpoint(UserByokModelEndpointProvider())

__all__ = ["UserByokModelEndpointProvider"]
