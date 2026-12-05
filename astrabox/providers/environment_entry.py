"""Environment entry policy selection through the platform provider loader."""

from __future__ import annotations

import inspect
import os
import time
from functools import lru_cache

from astrabox.common.utils.user_context import UserContext
from astrabox.persistence.repository.environment_repository import EnvironmentRepository
from astrabox.seams.environment_entry import ENTRY_POINT_GROUP, EnvironmentEntryPolicy

_REGISTERED: dict[str, EnvironmentEntryPolicy] = {}
_MEMBERSHIP_CACHE_TTL_S = 30.0
_MEMBERSHIP_CACHE_MAX = 4096
_MEMBERSHIP_CACHE: dict[tuple[str, str], tuple[bool, float]] = {}


def invalidate_environment_entry_cache(environment_name: str | None = None) -> None:
    """Clear cached environment membership decisions on membership changes."""
    if environment_name is None:
        _MEMBERSHIP_CACHE.clear()
        return
    stale = [key for key in _MEMBERSHIP_CACHE if key[0] == environment_name]
    for key in stale:
        _MEMBERSHIP_CACHE.pop(key, None)


class AuthenticatedEnvironmentEntryPolicy:
    """Every verified identity: the deployment's identity provider decides who signs in."""

    async def can_enter(self, user: UserContext, *, environment_name: str, operation: str) -> bool:
        return True


class MembersEnvironmentEntryPolicy:
    """The serving Environment's explicit member list."""

    async def can_enter(self, user: UserContext, *, environment_name: str, operation: str) -> bool:
        key = (environment_name, user.user_id)
        now = time.monotonic()
        cached = _MEMBERSHIP_CACHE.get(key)
        if cached is not None and (now - cached[1]) < _MEMBERSHIP_CACHE_TTL_S:
            return cached[0]
        allowed = await EnvironmentRepository().has_member(environment_name, user.user_id)
        if len(_MEMBERSHIP_CACHE) >= _MEMBERSHIP_CACHE_MAX:
            _MEMBERSHIP_CACHE.clear()
        _MEMBERSHIP_CACHE[key] = (bool(allowed), now)
        return bool(allowed)


def configured_environment_entry_policy_name() -> str:
    """The selected policy's name, as the deployment configured it."""
    return str(os.getenv("ASTRABOX_ENVIRONMENT_ENTRY_POLICY", "authenticated")).strip().lower()


def register_environment_entry_policy(name: str, policy: EnvironmentEntryPolicy) -> None:
    """Register an instance at the composition root, before serving requests."""
    name = name.strip().lower()
    if not name or not inspect.iscoroutinefunction(getattr(policy, "can_enter", None)):
        raise RuntimeError("Environment entry policy requires a name and async can_enter()")
    _REGISTERED[name] = policy
    configured_environment_entry_policy.cache_clear()


@lru_cache(maxsize=1)
def configured_environment_entry_policy() -> EnvironmentEntryPolicy:
    """Resolve the selected policy at startup; unknown names fail construction."""
    from astrabox.providers import load_provider

    name = configured_environment_entry_policy_name()
    if not name:
        raise RuntimeError("ASTRABOX_ENVIRONMENT_ENTRY_POLICY must not be empty")
    policy = _REGISTERED.get(name)
    if policy is None:
        target = load_provider(ENTRY_POINT_GROUP, name)
        policy = target() if isinstance(target, type) else target
    if not isinstance(policy, EnvironmentEntryPolicy) or not inspect.iscoroutinefunction(policy.can_enter):
        raise RuntimeError(f"Environment entry policy {name!r} must implement async can_enter()")
    return policy
