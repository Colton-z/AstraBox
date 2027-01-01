"""Self-serve personal Git Skill library management.

Every signed-in user manages reusable Git Skill descriptors under
``/api/v1/me/skills``. Metadata is stored in ``user_skills`` strictly scoped by
``owner_user_id``.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from typing import Any

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext, default_org_id
from astrabox.core.service.orchestrator.runtime.skill_sources import parse_skill_source
from astrabox.persistence.repository.user_skill_repository import (
    UserSkillNameTaken,
    UserSkillRepository,
)

_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _invalid_source(message: str) -> APIError:
    return APIError(code="INVALID_SKILL_SOURCE", message=message, status_code=400)


def _invalid_name(message: str) -> APIError:
    return APIError(code="INVALID_SKILL_NAME", message=message, status_code=400)


def _not_found(skill_id: str) -> APIError:
    return APIError(
        code="USER_SKILL_NOT_FOUND",
        message=f"personal skill '{skill_id}' not found",
        status_code=404,
    )


def _name_exists(name: str) -> APIError:
    return APIError(
        code="USER_SKILL_EXISTS",
        message=f"a personal skill named '{name}' already exists",
        status_code=409,
    )


def _validate_source(raw: Any) -> tuple[str, str]:
    cleaned = str(raw or "").strip()
    if not cleaned:
        raise _invalid_source("source must not be empty")
    try:
        parsed = parse_skill_source(cleaned)
    except APIError as exc:
        raise _invalid_source(exc.message) from None
    except ValueError as exc:
        raise _invalid_source(str(exc)) from None
    return cleaned, parsed.name


def _normalize_name(raw: Any, *, fallback: str | None = None) -> str:
    candidate = str(raw or "").strip()
    if not candidate:
        if fallback:
            candidate = fallback
        else:
            raise _invalid_name("name must not be empty")
    if not _SKILL_NAME_RE.fullmatch(candidate):
        raise _invalid_name(
            "name must be 1-128 characters starting with a letter or number using letters, numbers, '.', '_' or '-'"
        )
    return candidate


def _normalize_description(raw: Any) -> str | None:
    if raw is None:
        return None
    value = str(raw).strip()
    if len(value) > 500:
        raise APIError(
            code="INVALID_REQUEST",
            message="description must be 500 characters or fewer",
            status_code=400,
        )
    return value or None


def _public_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "skill_id": str(row["skill_id"]),
        "name": str(row["name"]),
        "source": str(row["source"]),
        "description": row.get("description"),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


class UserSkillService:
    """Manage user-owned personal Git Skill descriptors."""

    def __init__(self, *, repo: UserSkillRepository | None = None) -> None:
        self._repo = repo or UserSkillRepository()

    async def list_skills(self, user: UserContext) -> list[dict[str, Any]]:
        rows = await self._repo.list_for_user(user.user_id)
        return [_public_view(row) for row in rows]

    async def create_skill(
        self,
        user: UserContext,
        *,
        source: str,
        name: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        cleaned_source, derived_name = _validate_source(source)
        normalized_name = _normalize_name(name, fallback=derived_name)
        normalized_desc = _normalize_description(description)
        doc = {
            "skill_id": f"uskill_{uuid.uuid4().hex}",
            "org_id": user.org_id or default_org_id(),
            "owner_user_id": user.user_id,
            "name": normalized_name,
            "source": cleaned_source,
            "description": normalized_desc,
        }
        try:
            stored = await self._repo.create(doc)
        except UserSkillNameTaken:
            raise _name_exists(normalized_name) from None
        return _public_view(stored)

    async def update_skill(
        self,
        user: UserContext,
        skill_id: str,
        updates: Mapping[str, Any],
    ) -> dict[str, Any]:
        existing = await self._repo.get_owned(skill_id, user.user_id)
        if existing is None:
            raise _not_found(skill_id)
        clean: dict[str, Any] = {}
        derived_name: str | None = None
        if "source" in updates and updates["source"] is not None:
            cleaned_source, derived_name = _validate_source(updates["source"])
            clean["source"] = cleaned_source
        if "name" in updates:
            raw_name = updates["name"]
            if raw_name is None or not str(raw_name).strip():
                clean["name"] = _normalize_name(
                    None, fallback=derived_name or str(existing["name"])
                )
            else:
                clean["name"] = _normalize_name(raw_name)
        if "description" in updates:
            clean["description"] = _normalize_description(updates["description"])
        if not clean:
            return _public_view(existing)
        try:
            updated = await self._repo.update_owned(skill_id, user.user_id, clean)
        except UserSkillNameTaken:
            raise _name_exists(str(clean.get("name") or existing["name"])) from None
        if updated is None:
            raise _not_found(skill_id)
        return _public_view(updated)

    async def delete_skill(self, user: UserContext, skill_id: str) -> None:
        deleted = await self._repo.delete_owned(skill_id, user.user_id)
        if deleted is None:
            raise _not_found(skill_id)


__all__ = ["UserSkillService"]
