"""Contracts for user-issued scoped API keys: issuance, scoping, expiry, revocation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import (
    API_ADMIN_SCOPE,
    API_READ_SCOPE,
    API_WRITE_SCOPE,
    PLATFORM_ADMIN_ROLE,
    UserContext,
)
from astrabox.core.service.orchestrator.api_key_service import (
    SECRET_PREFIX,
    APIKeyService,
    digest_secret,
)
from astrabox.persistence.repository.api_key_repository import APIKeyRepository
from astrabox.persistence.sql import execute, fetch_one
from astrabox.persistence.sql.models.api_keys import UserAPIKey

pytestmark = pytest.mark.usefixtures("database")

_KEYS = UserAPIKey.__table__

_ALICE = UserContext(user_id="u-alice", org_id="org-1")
_ALICE_ADMIN = UserContext(user_id="u-alice", org_id="org-1", roles=[PLATFORM_ADMIN_ROLE])
_BOB = UserContext(user_id="u-bob", org_id="org-1")


def _service() -> APIKeyService:
    return APIKeyService(APIKeyRepository())


async def test_issue_default_scopes_stores_digest_only() -> None:
    service = _service()
    issued = await service.issue(_ALICE, name="ci-runner")

    secret = issued["secret"]
    assert secret.startswith(SECRET_PREFIX)
    assert issued["key_prefix"].startswith(SECRET_PREFIX)
    assert issued["key_prefix"] != secret
    assert issued["scopes"] == [API_READ_SCOPE, API_WRITE_SCOPE]
    assert issued["expires_at"] is None
    assert "secret_digest" not in issued

    row = await fetch_one(select(_KEYS).where(_KEYS.c.key_id == issued["key_id"]))
    assert row is not None
    assert row["secret_digest"] == digest_secret(secret)
    assert secret not in str(row)

    listed = await service.list(_ALICE)
    assert len(listed) == 1
    assert "secret" not in listed[0]
    assert "secret_digest" not in listed[0]
    assert listed[0]["key_id"] == issued["key_id"]


async def test_resolve_preserves_owner_and_narrows_admin_roles() -> None:
    service = _service()
    # Even when an admin issues a read/write key, resolving it must NOT grant admin role.
    issued = await service.issue(
        _ALICE_ADMIN,
        name="readonly-bot",
        scopes=[API_WRITE_SCOPE, API_READ_SCOPE, API_READ_SCOPE],
    )
    assert issued["scopes"] == [API_READ_SCOPE, API_WRITE_SCOPE]

    resolved = await service.resolve(issued["secret"])
    assert resolved.user_id == "u-alice"
    assert resolved.org_id == "org-1"
    assert resolved.api_scopes == [API_READ_SCOPE, API_WRITE_SCOPE]
    assert resolved.roles == []


async def test_only_admin_can_issue_admin_scope_key() -> None:
    service = _service()
    with pytest.raises(APIError) as caught:
        await service.issue(_ALICE, name="escalate", scopes=[API_READ_SCOPE, API_ADMIN_SCOPE])
    assert caught.value.code == "ADMIN_ROLE_REQUIRED"
    assert caught.value.status_code == 403

    issued = await service.issue(
        _ALICE_ADMIN,
        name="ops-cli",
        scopes=[API_READ_SCOPE, API_ADMIN_SCOPE],
    )
    resolved = await service.resolve(issued["secret"])
    assert resolved.roles == [PLATFORM_ADMIN_ROLE]
    assert resolved.api_scopes == [API_READ_SCOPE, API_ADMIN_SCOPE]


async def test_invalid_scopes_and_expiry_are_rejected() -> None:
    service = _service()
    for bad_scopes in ([], ["astrabox:superuser"], "astrabox:read"):
        with pytest.raises(APIError) as caught:
            await service.issue(_ALICE, name="bad", scopes=bad_scopes)  # type: ignore[arg-type]
        assert caught.value.code == "INVALID_REQUEST"
        assert caught.value.status_code == 400

    for bad_days in (0, -5, True):
        with pytest.raises(APIError) as caught:
            await service.issue(_ALICE, name="bad", expires_in_days=bad_days)  # type: ignore[arg-type]
        assert caught.value.code == "INVALID_REQUEST"
        assert caught.value.status_code == 400


async def test_expired_key_raises_token_expired() -> None:
    service = _service()
    issued = await service.issue(_ALICE, name="temp", expires_in_days=7)
    past = datetime.now(timezone.utc) - timedelta(seconds=5)
    await execute(
        update(_KEYS).where(_KEYS.c.key_id == issued["key_id"]).values(expires_at=past)
    )

    with pytest.raises(APIError) as caught:
        await service.resolve(issued["secret"])
    assert caught.value.code == "TOKEN_EXPIRED"
    assert caught.value.status_code == 401


async def test_revoked_and_unknown_keys_raise_unauthorized() -> None:
    service = _service()
    issued = await service.issue(_ALICE, name="laptop", scopes=[API_READ_SCOPE])
    secret = issued["secret"]
    await service.resolve(secret)

    await service.revoke(_ALICE, issued["key_id"])
    for candidate in (secret, SECRET_PREFIX + "never-issued", "not-prefixed", ""):
        with pytest.raises(APIError) as caught:
            await service.resolve(candidate)
        assert caught.value.code == "UNAUTHORIZED"
        assert caught.value.status_code == 401


async def test_revoking_another_users_key_returns_not_found() -> None:
    service = _service()
    issued = await service.issue(_ALICE, name="alice-key")

    with pytest.raises(APIError) as caught:
        await service.revoke(_BOB, issued["key_id"])
    assert caught.value.code == "API_KEY_NOT_FOUND"
    assert caught.value.status_code == 404


async def test_api_key_identity_cannot_manage_api_keys() -> None:
    service = _service()
    key_user = UserContext(
        user_id="u-alice",
        org_id="org-1",
        roles=[PLATFORM_ADMIN_ROLE],
        api_scopes=[API_READ_SCOPE, API_WRITE_SCOPE, API_ADMIN_SCOPE],
    )
    with pytest.raises(APIError) as caught:
        await service.issue(key_user, name="nested")
    assert caught.value.code == "API_KEY_MANAGEMENT_FORBIDDEN"
    assert caught.value.status_code == 403

    with pytest.raises(APIError) as caught:
        await service.list(key_user)
    assert caught.value.code == "API_KEY_MANAGEMENT_FORBIDDEN"
    assert caught.value.status_code == 403

    with pytest.raises(APIError) as caught:
        await service.revoke(key_user, "apk_missing")
    assert caught.value.code == "API_KEY_MANAGEMENT_FORBIDDEN"
    assert caught.value.status_code == 403
