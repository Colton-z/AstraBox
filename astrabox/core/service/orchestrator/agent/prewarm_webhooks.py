"""Agent-scoped, revocable authority to request a rebuild without starting a Session."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from collections.abc import AsyncIterable, Mapping
from typing import Any

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.webhook_signature import signed_digest_refusal
from astrabox.persistence.repository.prewarm_webhook_repository import PrewarmWebhookRepository
from astrabox.providers.secret_store import EncryptedCollectionSecretStore
from astrabox.seams.secrets import secret_store_for_name

_MAX_BODY_BYTES = 25 * 1024 * 1024
_DELIVERY_HEADERS = (
    "idempotency-key", "webhook-id", "x-github-delivery", "x-gitea-delivery",
    "x-gitlab-event-uuid", "x-gitlab-webhook-uuid",
)


def _store() -> EncryptedCollectionSecretStore:
    store = secret_store_for_name(None)
    if not isinstance(store, EncryptedCollectionSecretStore):
        raise APIError(
            code="PREWARM_WEBHOOK_SECRET_STORE_UNSUPPORTED", status_code=500,
            message="prewarm webhooks require a secret store that supports transactional sealing",
        )
    return store


def unauthorized() -> APIError:
    return APIError(code="UNAUTHORIZED", status_code=401, message="invalid prewarm webhook credential")


def _conflict() -> APIError:
    return APIError(
        code="PREWARM_WEBHOOK_CONFLICT", status_code=409,
        message="webhook name in use or configuration changed, reload the Agent's webhooks",
    )


def _scope(repo: PrewarmWebhookRepository, agent_id: str) -> str:
    return f"prewarm/{repo.environment_name}/{agent_id}"


async def _managed_hook(
    repo: PrewarmWebhookRepository, agent_id: str, webhook_id: str,
) -> dict[str, Any]:
    hook = await repo.get(webhook_id) if re.fullmatch("[a-f0-9]{32}", webhook_id) else None
    if not hook or hook["agent_id"] != agent_id:
        raise APIError(code="NOT_FOUND", status_code=404, message="prewarm webhook not found")
    return hook


async def issue(
    repo: PrewarmWebhookRepository, agent: dict[str, Any], *,
    name: str = "", rotate_id: str | None = None,
) -> dict[str, str]:
    agent_id, version = agent["agent_id"], agent["version"]
    hook = await _managed_hook(repo, agent_id, rotate_id) if rotate_id is not None else None
    if hook:
        name = hook["name"]
    name = name.strip()
    if not name or len(name) > 100 or not name.isprintable():
        raise APIError(code="INVALID_REQUEST", status_code=400, message="invalid webhook name")
    webhook_id = hook["webhook_id"] if hook else uuid.uuid4().hex
    secret = secrets.token_hex(32)
    sealed = await _store().seal(scope=_scope(repo, agent_id), key=webhook_id, value=secret)
    if hook:
        saved = await repo.change(agent_id, version, hook, replacement=sealed)
    else:
        saved = await repo.create(agent_id, version, webhook_id, name, sealed)
    if not saved:
        raise _conflict()
    return {"webhook_id": webhook_id, "name": name, "secret": secret}


async def revoke(
    repo: PrewarmWebhookRepository, agent: dict[str, Any], webhook_id: str,
) -> None:
    hook = await _managed_hook(repo, agent["agent_id"], webhook_id)
    if not await repo.change(agent["agent_id"], agent["version"], hook):
        raise _conflict()


async def verify(
    repo: PrewarmWebhookRepository, webhook_id: str, headers: Mapping[str, str],
    body: AsyncIterable[bytes],
) -> tuple[dict[str, Any], str | None]:
    """Verify the wire bytes. Payloads are never parsed, logged or handed to the runtime."""
    if not re.fullmatch("[a-f0-9]{32}", webhook_id):
        raise unauthorized()
    hook = await repo.get(webhook_id)
    if not hook:
        raise unauthorized()
    secret = await _store().unseal(
        scope=_scope(repo, hook["agent_id"]), key=webhook_id, sealed=hook["sealed_secret"],
    )
    if not secret:
        raise unauthorized()
    # The sender can use a native raw-body HMAC, AstraBox's timestamped signature
    # or a shared token. An invalid signature cannot fall through to token auth.
    native = "x-hub-signature-256" in headers or "x-gitea-signature" in headers
    signed = "x-webhook-signature" in headers or "x-webhook-timestamp" in headers
    if not native and not signed:
        scheme, _, bearer = headers.get("authorization", "").partition(" ")
        token = headers.get("x-webhook-secret", headers.get(
            "x-gitlab-token", bearer if scheme.lower() == "bearer" else "",
        ))
        if not hmac.compare_digest(token.encode(), secret.encode()):
            raise unauthorized()
    digest = hmac.new(secret.encode(), digestmod="sha256") if native else hashlib.sha256()
    size = 0
    async for chunk in body:
        size += len(chunk)
        if size > _MAX_BODY_BYTES:
            raise APIError(
                code="PREWARM_WEBHOOK_TOO_LARGE", status_code=413,
                message="prewarm webhook body exceeds 25 MiB",
            )
        if native or signed:
            digest.update(chunk)
    if native:
        expected = digest.hexdigest()
        if "x-hub-signature-256" in headers:
            supplied = headers["x-hub-signature-256"]
            expected = "sha256=" + expected
        else:
            supplied = headers["x-gitea-signature"]
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise unauthorized()
    elif signed and signed_digest_refusal(secret, headers, digest.hexdigest()):
        raise unauthorized()

    # An empty POST is a legitimate new request each time. Deduplicate explicit
    # delivery IDs, never the contents of a generic sender's request.
    delivery_id = next((headers[k] for k in _DELIVERY_HEADERS if headers.get(k)), None)
    return hook, hashlib.sha256(delivery_id.encode()).hexdigest() if delivery_id else None
