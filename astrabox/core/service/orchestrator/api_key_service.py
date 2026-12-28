"""Issue, list, revoke, and verify user-issued scoped API keys.

Scoped API keys let any authenticated user (or automation acting for them) call
AstraBox REST, WebSocket, and A2A routes with a long-lived bearer credential
narrowed to explicit ``astrabox:*`` scopes, without sharing the deployment's
global OAuth client secret or waiting on short-lived token refreshes.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from typing import Any

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.time_utils import plus_seconds_iso, utcnow_iso
from astrabox.common.utils.user_context import (
    API_ADMIN_SCOPE,
    API_READ_SCOPE,
    API_WRITE_SCOPE,
    PLATFORM_ADMIN_ROLE,
    UserContext,
)
from astrabox.persistence.repository.api_key_repository import APIKeyRepository

#: Wire prefix letting identity middleware recognize personal API keys without
#: querying the database for every bearer JWT or OAuth access token.
SECRET_PREFIX = "astrabox_ak_"

#: Canonical scope ordering accepted on personal API keys.
ALLOWED_SCOPES: tuple[str, ...] = (API_READ_SCOPE, API_WRITE_SCOPE, API_ADMIN_SCOPE)
DEFAULT_SCOPES: tuple[str, ...] = (API_READ_SCOPE, API_WRITE_SCOPE)

_MAX_NAME_LENGTH = 200
_KEY_PREFIX_VISIBLE_SUFFIX = 6


def digest_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _normalize_scopes(raw_scopes: Any) -> list[str]:
    if raw_scopes is None:
        return list(DEFAULT_SCOPES)
    if not isinstance(raw_scopes, list):
        raise APIError(
            code="INVALID_REQUEST",
            message="scopes must be a list of strings",
            status_code=400,
        )
    if not raw_scopes:
        raise APIError(
            code="INVALID_REQUEST",
            message="at least one scope is required",
            status_code=400,
        )
    requested: set[str] = set()
    for item in raw_scopes:
        if not isinstance(item, str):
            raise APIError(
                code="INVALID_REQUEST",
                message="scopes entries must be strings",
                status_code=400,
            )
        scope = item.strip()
        if scope not in ALLOWED_SCOPES:
            raise APIError(
                code="INVALID_REQUEST",
                message=f"unsupported scope {scope!r}; allowed: {', '.join(ALLOWED_SCOPES)}",
                status_code=400,
            )
        requested.add(scope)
    return [scope for scope in ALLOWED_SCOPES if scope in requested]


def _require_interactive_user(user: UserContext) -> None:
    if user.api_scopes is not None:
        raise APIError(
            code="API_KEY_MANAGEMENT_FORBIDDEN",
            message="API keys cannot manage API keys; sign in directly to issue or revoke keys",
            status_code=403,
        )


class APIKeyService:
    def __init__(self, repo: APIKeyRepository | None = None) -> None:
        self._repo = repo or APIKeyRepository()
        self._last_touch: dict[str, float] = {}
        self._touch_tasks: set[asyncio.Task[Any]] = set()

    def _schedule_touch(self, key_id: str) -> None:
        if not key_id:
            return
        now_mono = time.monotonic()
        if (now_mono - self._last_touch.get(key_id, 0.0)) < 60.0:
            return
        if len(self._last_touch) >= 4096:
            self._last_touch.clear()
        self._last_touch[key_id] = now_mono
        task = asyncio.create_task(self._touch_safe(key_id))
        self._touch_tasks.add(task)
        task.add_done_callback(self._touch_tasks.discard)

    async def _touch_safe(self, key_id: str) -> None:
        try:
            await self._repo.touch(key_id)
        except Exception:
            pass

    async def issue(
        self,
        user: UserContext,
        *,
        name: str,
        scopes: list[str] | None = None,
        expires_in_days: int | None = None,
    ) -> dict[str, Any]:
        """Mint one API key. The secret is returned here and nowhere else."""
        _require_interactive_user(user)
        clean_name = str(name or "").strip()
        if not clean_name or len(clean_name) > _MAX_NAME_LENGTH:
            raise APIError(
                code="INVALID_REQUEST",
                message=f"name is required and at most {_MAX_NAME_LENGTH} characters",
                status_code=400,
            )
        clean_scopes = _normalize_scopes(scopes)
        if API_ADMIN_SCOPE in clean_scopes and PLATFORM_ADMIN_ROLE not in user.roles:
            raise APIError(
                code="ADMIN_ROLE_REQUIRED",
                message="admin role required to issue an astrabox:admin API key",
                status_code=403,
            )
        expires_at = None
        if expires_in_days is not None:
            if isinstance(expires_in_days, bool) or not isinstance(expires_in_days, int):
                raise APIError(
                    code="INVALID_REQUEST",
                    message="expires_in_days must be a positive integer",
                    status_code=400,
                )
            if expires_in_days <= 0:
                raise APIError(
                    code="INVALID_REQUEST",
                    message="expires_in_days must be positive; omit it for no expiry",
                    status_code=400,
                )
            expires_at = plus_seconds_iso(expires_in_days * 86_400)

        secret = SECRET_PREFIX + secrets.token_urlsafe(32)
        key_prefix = secret[: len(SECRET_PREFIX) + _KEY_PREFIX_VISIBLE_SUFFIX]
        row = await self._repo.create(
            user_id=user.user_id,
            org_id=getattr(user, "org_id", None),
            name=clean_name,
            key_prefix=key_prefix,
            scopes=clean_scopes,
            secret_digest=digest_secret(secret),
            expires_at=expires_at,
        )
        return {**public_view(row), "secret": secret}

    async def list(self, user: UserContext) -> list[dict[str, Any]]:
        _require_interactive_user(user)
        return [public_view(row) for row in await self._repo.list_for_user(user.user_id)]

    async def revoke(self, user: UserContext, key_id: str) -> None:
        _require_interactive_user(user)
        deleted = await self._repo.delete(user_id=user.user_id, key_id=str(key_id or ""))
        if not deleted:
            # 404 rather than 403 so callers cannot probe whether another user's key exists.
            raise APIError(
                code="API_KEY_NOT_FOUND",
                message="no such API key",
                status_code=404,
            )

    async def resolve(self, secret: str) -> UserContext:
        """Resolve a presented API key to its owner's scoped ``UserContext``.

        Revoked, malformed, and unknown keys all answer ``UNAUTHORIZED`` so a
        probing caller learns nothing about which keys exist. Expiry keeps
        ``TOKEN_EXPIRED`` because the recovery action differs.
        """
        presented = str(secret or "").strip()
        if not presented.startswith(SECRET_PREFIX):
            raise APIError(
                code="UNAUTHORIZED",
                message="API key is not valid",
                status_code=401,
            )
        presented_digest = digest_secret(presented)
        row = await self._repo.find_by_digest(presented_digest)
        if not isinstance(row, dict) or not hmac.compare_digest(
            str(row.get("secret_digest") or ""), presented_digest
        ):
            raise APIError(
                code="UNAUTHORIZED",
                message="API key is not valid",
                status_code=401,
            )
        expires_at = str(row.get("expires_at") or "")
        if expires_at and expires_at <= utcnow_iso():
            raise APIError(
                code="TOKEN_EXPIRED",
                message="API key expired; issue a new key",
                status_code=401,
            )
        self._schedule_touch(str(row.get("key_id") or ""))
        scopes = [s for s in (row.get("scopes") or []) if isinstance(s, str)]
        roles = [PLATFORM_ADMIN_ROLE] if API_ADMIN_SCOPE in scopes else []
        return UserContext(
            user_id=str(row.get("user_id") or ""),
            org_id=str(row.get("org_id") or "") or None,
            roles=roles,
            api_scopes=scopes,
        )


def public_view(row: dict[str, Any]) -> dict[str, Any]:
    """Every field except the digest — a secret is never readable after issuance."""
    return {
        "key_id": str(row.get("key_id") or ""),
        "name": str(row.get("name") or ""),
        "key_prefix": str(row.get("key_prefix") or ""),
        "scopes": [str(scope) for scope in (row.get("scopes") or [])],
        "expires_at": row.get("expires_at"),
        "created_at": row.get("created_at"),
        "last_used_at": row.get("last_used_at"),
    }
