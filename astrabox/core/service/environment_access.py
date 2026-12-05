"""Environment entry permission, independent of Agent and conversation ACLs."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Iterator

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import PLATFORM_ADMIN_ROLE, UserContext
from astrabox.persistence.provider import get_persistence
from astrabox.providers.environment_entry import configured_environment_entry_policy

logger = get_logger(__name__)

#: Request-scoped set of ``user_id`` verified for environment access in this call stack.
_VERIFIED_ENVIRONMENT_ACCESS: ContextVar[frozenset[str] | None] = ContextVar(
    "astrabox_verified_environment_access",
    default=None,
)


@contextmanager
def environment_access_scope() -> Iterator[None]:
    """Scope in-request environment-access verification memoization to one request."""
    token = _VERIFIED_ENVIRONMENT_ACCESS.set(frozenset())
    try:
        yield
    finally:
        _VERIFIED_ENVIRONMENT_ACCESS.reset(token)


async def can_enter_environment(user: UserContext | None, *, operation: str) -> bool:
    """Apply the selected entry policy or explicit administrator authority.

    The deployment endpoint selects the Environment. Callers cannot change it
    through a resource id or request header. A platform administrator enters
    even when the policy denies or cannot answer; that privileged entry is
    logged with its actor, destination and operation.
    """
    if user is None or not user.user_id.strip():
        return False
    name = get_persistence().environment_name
    try:
        allowed = await configured_environment_entry_policy().can_enter(
            user, environment_name=name, operation=operation,
        )
        if not isinstance(allowed, bool):
            raise TypeError("Environment entry policy must return a bool")
    except Exception as exc:
        logger.exception("Environment entry policy failed: actor=%s environment=%s", user.user_id, name)
        if PLATFORM_ADMIN_ROLE not in user.roles:
            raise APIError(
                code="ENVIRONMENT_ENTRY_POLICY_UNAVAILABLE", status_code=503,
                message="the Environment entry policy could not verify access",
            ) from exc
        allowed = False
    if allowed or PLATFORM_ADMIN_ROLE not in user.roles:
        return allowed
    logger.info(
        "platform administrator entered Environment outside its entry policy: actor=%s environment=%s operation=%s",
        user.user_id, name, operation,
    )
    return True


async def require_environment_access(user: UserContext | None, *, operation: str) -> None:
    """Reject an unauthenticated identity or an entry the selected policy denies."""
    if user is None or not user.user_id.strip():
        raise APIError(code="UNAUTHORIZED", status_code=401, message="an authenticated identity is required")
    verified = _VERIFIED_ENVIRONMENT_ACCESS.get()
    if verified is not None and user.user_id in verified:
        return
    if await can_enter_environment(user, operation=operation):
        if verified is not None:
            _VERIFIED_ENVIRONMENT_ACCESS.set(verified | {user.user_id})
        return
    raise APIError(
        code="ENVIRONMENT_ACCESS_DENIED", status_code=403,
        message="this account has not been granted access to this Environment",
        data={"environment_name": get_persistence().environment_name},
    )
