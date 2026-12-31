"""Mint Session-scoped LiteLLM virtual keys at claim time.

A prepared engine child cannot carry Session identity in its frozen
environment, so identity rides the credential instead: the claim path mints a
key whose metadata names the Session, the egress sidecar substitutes the
child's per-slot placeholder for it, and the gateway's pre-call hook copies
the metadata into Langfuse's trace fields. Created at claim rather than
updated so the proxy's in-memory key cache can never serve a stale identity
for the first turn.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import os
import time

import httpx

from astrabox.common.http_pool import managed_async_client
from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.identity.session_signing import session_signing_secret
from astrabox.providers.litellm_shared_auth import (
    MODEL_INFERENCE_PASSTHROUGH_ROUTES,
    SANDBOX_INFERENCE_KEY_TYPE,
    inference_key_metadata,
    session_inference_key,
)

logger = get_logger(__name__)

_ENSURED_SESSION_KEY_TTL_S = 600.0
_ENSURED_SESSION_KEY_MAX = 4096
_ENSURED_SESSION_KEYS: OrderedDict[
    tuple[str, str, str, tuple[str, ...]], float
] = OrderedDict()


def reset_session_key_cache() -> None:
    """Clear the in-process Session virtual-key cache (intended for tests)."""
    _ENSURED_SESSION_KEYS.clear()


def _remember_session_key(cache_key: tuple[str, str, str, tuple[str, ...]]) -> None:
    _ENSURED_SESSION_KEYS[cache_key] = time.monotonic() + _ENSURED_SESSION_KEY_TTL_S
    _ENSURED_SESSION_KEYS.move_to_end(cache_key)
    while len(_ENSURED_SESSION_KEYS) > _ENSURED_SESSION_KEY_MAX:
        _ENSURED_SESSION_KEYS.popitem(last=False)


def _forget_session_key(*, base: str, key: str) -> None:
    stale = [entry for entry in _ENSURED_SESSION_KEYS if entry[0] == base and entry[1] == key]
    for entry in stale:
        _ENSURED_SESSION_KEYS.pop(entry, None)


SESSION_KEY_METADATA_SESSION_FIELD = "astrabox_session_id"
SESSION_KEY_METADATA_USER_FIELD = "astrabox_user_id"


async def _reconcile_existing_key(
    client: httpx.AsyncClient,
    *,
    base: str,
    key: str,
    headers: dict[str, str],
    user_id: str | None = None,
) -> bool:
    current = await client.get(f"{base}/key/info", params={"key": key}, headers=headers)
    if current.status_code != 200:
        return False
    info = current.json()["info"]
    metadata = info.get("metadata")
    existing_user_id = str(info.get("user_id") or "").strip()
    normalized_user_id = str(user_id or "").strip()
    base_meta = dict(metadata) if isinstance(metadata, dict) else {}
    if normalized_user_id:
        base_meta[SESSION_KEY_METADATA_USER_FIELD] = normalized_user_id
    desired = inference_key_metadata(base_meta)
    needs_user_update = bool(normalized_user_id and existing_user_id != normalized_user_id)
    if desired != metadata or needs_user_update:
        update_payload: dict[str, object] = {"key": key, "metadata": desired}
        if normalized_user_id:
            update_payload["user_id"] = normalized_user_id
        updated = await client.post(
            f"{base}/key/update", json=update_payload, headers=headers,
        )
        if updated.status_code != 200:
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message=f"cannot reconcile existing Session model key grants (HTTP {updated.status_code})",
                status_code=502,
            )
    return True


async def ensure_session_inference_key(
    session_id: str,
    *,
    user_id: str | None = None,
    prefer_existing: bool = False,
) -> str:
    """Create (or confirm) this Session's virtual key; return its value.

    Idempotent by construction: the value is derived, so a re-claim after
    recovery asks the gateway for the same key and reconciles its native
    model protocol grants when it already exists. Any other refusal is raised — a Session whose key cannot exist
    would spend an identity the gateway refuses on its first model call, and
    that must fail the claim, not the turn.
    """

    from astrabox.providers.model import LiteLLMModelEndpointProvider

    target = str(session_id or "").strip()
    if not target:
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message="a session inference key requires a session id",
            status_code=500,
        )
    master_key = str(os.environ.get("LITELLM_MASTER_KEY") or "").strip()
    if not master_key:
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=(
                "cannot mint a Session model key without LITELLM_MASTER_KEY; "
                "the gateway management credential is a deployment input"
            ),
            status_code=500,
        )
    normalized_user_id = str(user_id or "").strip()
    key = session_inference_key(session_signing_secret(), target)
    base = LiteLLMModelEndpointProvider.server_side_base_url().rstrip("/")
    cache_key = (base, key, normalized_user_id, tuple(MODEL_INFERENCE_PASSTHROUGH_ROUTES))
    now = time.monotonic()
    deadline = _ENSURED_SESSION_KEYS.get(cache_key)
    if deadline is not None:
        if now < deadline:
            _ENSURED_SESSION_KEYS.move_to_end(cache_key)
            return key
        _ENSURED_SESSION_KEYS.pop(cache_key, None)

    payload: dict[str, object] = {
        "key": key,
        "key_alias": f"astrabox-session-{target}",
        "key_type": SANDBOX_INFERENCE_KEY_TYPE,
        **(
            {"user_id": normalized_user_id}
            if normalized_user_id
            else {}
        ),
        "metadata": inference_key_metadata({
            SESSION_KEY_METADATA_SESSION_FIELD: target,
            **(
                {SESSION_KEY_METADATA_USER_FIELD: normalized_user_id}
                if normalized_user_id
                else {}
            ),
        }),
    }
    auth_headers = {"Authorization": f"Bearer {master_key}"}
    async with managed_async_client(
        httpx_module=httpx,
        name="litellm_session_keys",
        timeout=15.0,
        max_connections=32,
        max_keepalive_connections=16,
    ) as client:
        if prefer_existing and await _reconcile_existing_key(
            client,
            base=base,
            key=key,
            headers=auth_headers,
            user_id=normalized_user_id or None,
        ):
            _remember_session_key(cache_key)
            return key
        response = await client.post(
            f"{base}/key/generate",
            content=json.dumps(payload),
            headers={
                **auth_headers,
                "Content-Type": "application/json",
            },
            timeout=15.0,
        )
        if response.status_code == 200:
            logger.info("minted session model key: session=%s", target)
            _remember_session_key(cache_key)
            return key
        body = response.text[:300]
        if "already exists" in body or "duplicate" in body.lower():
            if not await _reconcile_existing_key(
                client,
                base=base,
                key=key,
                headers=auth_headers,
                user_id=normalized_user_id or None,
            ):
                raise APIError(
                    code="AGENT_RUNTIME_ERROR",
                    message="cannot read existing Session model key grants",
                    status_code=502,
                )
            _remember_session_key(cache_key)
            return key
    raise APIError(
        code="AGENT_RUNTIME_ERROR",
        message=(
            f"the gateway refused this Session's model key "
            f"(HTTP {response.status_code}): {body}"
        ),
        status_code=502,
    )


async def delete_session_inference_key(session_id: str) -> bool:
    """Best-effort removal of a dead Session's key; True when deleted.

    Called by slot-ledger pruning, not teardown hot paths: a leaked key is
    spend-scoped and expires with the deployment's rotation, so cleanup is
    garbage collection, never a correctness gate.
    """

    target = str(session_id or "").strip()
    master_key = str(os.environ.get("LITELLM_MASTER_KEY") or "").strip()
    if not target or not master_key:
        return False
    from astrabox.providers.model import LiteLLMModelEndpointProvider

    key = session_inference_key(session_signing_secret(), target)
    base = LiteLLMModelEndpointProvider.server_side_base_url().rstrip("/")
    _forget_session_key(base=base, key=key)
    async with managed_async_client(
        httpx_module=httpx,
        name="litellm_session_keys",
        timeout=15.0,
        max_connections=32,
        max_keepalive_connections=16,
    ) as client:
        response = await client.post(
            f"{base}/key/delete",
            content=json.dumps({"keys": [key]}),
            headers={
                "Authorization": f"Bearer {master_key}",
                "Content-Type": "application/json",
            },
            timeout=15.0,
        )
    if response.status_code != 200:
        logger.warning(
            "session model key delete refused: session=%s status=%s",
            target,
            response.status_code,
        )
        return False
    return True
