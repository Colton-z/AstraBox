"""Self-serve personal Git Plugin library management.

Every signed-in user manages reusable Git Plugin descriptors under
``/api/v1/me/plugins``. Metadata is stored in ``user_plugins`` strictly scoped
by ``owner_user_id``.
"""

from __future__ import annotations

import posixpath
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext, default_org_id
from astrabox.core.service.orchestrator.runtime.packages import (
    normalize_packages,
    package_egress_hosts,
)
from astrabox.persistence.repository.user_plugin_repository import (
    UserPluginNameTaken,
    UserPluginRepository,
)

_PLUGIN_KIND_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PROTOCOLS = frozenset({"https", "ssh"})
_SSH_SCP_RE = re.compile(r"^[^@\s]+@[^:\s]+:.+")


def _invalid_kind(message: str) -> APIError:
    return APIError(code="INVALID_PLUGIN_KIND", message=message, status_code=400)


def _invalid_url(message: str) -> APIError:
    return APIError(code="INVALID_PLUGIN_URL", message=message, status_code=400)


def _invalid_spec(message: str) -> APIError:
    return APIError(code="INVALID_PLUGIN_SPEC", message=message, status_code=400)


def _not_found(plugin_id: str) -> APIError:
    return APIError(
        code="USER_PLUGIN_NOT_FOUND",
        message=f"personal plugin '{plugin_id}' not found",
        status_code=404,
    )


def _name_exists(name: str) -> APIError:
    return APIError(
        code="USER_PLUGIN_EXISTS",
        message=f"a personal plugin named '{name}' already exists",
        status_code=409,
    )


def _normalize_kind(raw: Any) -> str:
    kind = str(raw or "").strip().lower()
    if not _PLUGIN_KIND_RE.fullmatch(kind):
        raise _invalid_kind(
            "kind must be lower-case letters, digits, or hyphens (e.g. 'claude-plugin', 'codex-plugin', 'agent-plugin', 'hermes-plugin')"
        )
    return kind


def _normalize_protocol(raw: Any) -> str:
    protocol = str(raw or "https").strip().lower()
    if protocol not in _PROTOCOLS:
        raise _invalid_spec("protocol must be 'https' or 'ssh'")
    return protocol


def _validate_url(url_raw: Any, protocol: str) -> str:
    url = str(url_raw or "").strip()
    if not url or "\0" in url:
        raise _invalid_url("url must not be empty")
    if protocol == "https":
        parsed = urlsplit(url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise _invalid_url("https plugins require a valid https:// repository URL")
        if parsed.username is not None or parsed.password is not None:
            raise _invalid_url("https plugin URLs must not embed credentials or tokens")
    else:
        if url.startswith("ssh://"):
            parsed = urlsplit(url)
            if not parsed.hostname:
                raise _invalid_url("ssh:// plugin URL requires a hostname")
        elif not _SSH_SCP_RE.fullmatch(url):
            raise _invalid_url("ssh plugin URL must be git@host:org/repo or ssh://...")
    return url


def _normalize_depth(raw: Any) -> int | None:
    if raw is None or raw == "":
        return 1
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1 or raw > 100:
        raise _invalid_spec("depth must be an integer between 1 and 100")
    return raw


def _normalize_branch(raw: Any) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip()
    if len(val) > 256:
        raise _invalid_spec("branch must be 256 characters or fewer")
    return val or None


def _normalize_paths(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise _invalid_spec("paths must be a list of relative directory strings")
    out: list[str] = []
    for item in raw:
        cleaned = str(item or "").strip().strip("/")
        if not cleaned:
            continue
        if cleaned.startswith("/") or ".." in cleaned.split("/"):
            raise _invalid_spec("plugin paths must stay inside the repository")
        if cleaned not in out:
            out.append(cleaned)
    return out


def _derive_name(url: str, paths: list[str]) -> str:
    if paths:
        candidate = posixpath.basename(paths[0].rstrip("/"))
    else:
        trimmed = url.rstrip("/")
        if trimmed.endswith(".git"):
            trimmed = trimmed[:-4]
        candidate = re.split(r"[/:]", trimmed)[-1]
    candidate = re.sub(r"[^A-Za-z0-9._-]+", "-", candidate).strip(".-_")
    return candidate[:128] or "plugin"


def _normalize_name(raw: Any, *, fallback: str) -> str:
    candidate = str(raw or "").strip() or fallback
    if not _PLUGIN_NAME_RE.fullmatch(candidate):
        raise _invalid_spec(
            "name must be 1-128 characters starting with a letter or number using letters, numbers, '.', '_' or '-'"
        )
    return candidate


def _normalize_description(raw: Any) -> str | None:
    if raw is None:
        return None
    value = str(raw).strip()
    if len(value) > 500:
        raise _invalid_spec("description must be 500 characters or fewer")
    return value or None


def _validate_package_spec(
    *,
    kind: str,
    url: str,
    protocol: str,
    branch: str | None,
    depth: int | None,
    paths: list[str],
) -> None:
    spec: dict[str, Any] = {
        "kind": kind,
        "url": url,
        "protocol": protocol,
        "branch": branch or "",
        "depth": depth,
        "paths": paths,
    }
    try:
        normalized = normalize_packages([spec])
        package_egress_hosts({"packages": normalized})
    except APIError as exc:
        raise _invalid_spec(exc.message) from None
    except ValueError as exc:
        raise _invalid_spec(str(exc)) from None


def _public_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "plugin_id": str(row["plugin_id"]),
        "name": str(row["name"]),
        "kind": str(row["kind"]),
        "url": str(row["url"]),
        "protocol": str(row["protocol"]),
        "branch": row.get("branch"),
        "depth": row.get("depth"),
        "paths": list(row.get("paths") or []),
        "description": row.get("description"),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


class UserPluginService:
    """Manage user-owned personal Git Plugin descriptors."""

    def __init__(self, *, repo: UserPluginRepository | None = None) -> None:
        self._repo = repo or UserPluginRepository()

    async def list_plugins(self, user: UserContext) -> list[dict[str, Any]]:
        rows = await self._repo.list_for_user(user.user_id)
        return [_public_view(row) for row in rows]

    async def create_plugin(
        self,
        user: UserContext,
        *,
        kind: str,
        url: str,
        name: str | None = None,
        protocol: str = "https",
        branch: str | None = None,
        depth: int | None = 1,
        paths: Sequence[str] | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        clean_kind = _normalize_kind(kind)
        clean_protocol = _normalize_protocol(protocol)
        clean_url = _validate_url(url, clean_protocol)
        clean_branch = _normalize_branch(branch)
        clean_depth = _normalize_depth(depth)
        clean_paths = _normalize_paths(paths)
        clean_desc = _normalize_description(description)

        _validate_package_spec(
            kind=clean_kind,
            url=clean_url,
            protocol=clean_protocol,
            branch=clean_branch,
            depth=clean_depth,
            paths=clean_paths,
        )

        derived = _derive_name(clean_url, clean_paths)
        clean_name = _normalize_name(name, fallback=derived)

        doc = {
            "plugin_id": f"uplug_{uuid.uuid4().hex}",
            "org_id": user.org_id or default_org_id(),
            "owner_user_id": user.user_id,
            "name": clean_name,
            "kind": clean_kind,
            "url": clean_url,
            "protocol": clean_protocol,
            "branch": clean_branch,
            "depth": clean_depth,
            "paths": clean_paths,
            "description": clean_desc,
        }
        try:
            stored = await self._repo.create(doc)
        except UserPluginNameTaken:
            raise _name_exists(clean_name) from None
        return _public_view(stored)

    async def update_plugin(
        self,
        user: UserContext,
        plugin_id: str,
        updates: Mapping[str, Any],
    ) -> dict[str, Any]:
        existing = await self._repo.get_owned(plugin_id, user.user_id)
        if existing is None:
            raise _not_found(plugin_id)

        eff_kind = _normalize_kind(updates["kind"]) if updates.get("kind") is not None else str(existing["kind"])
        eff_protocol = (
            _normalize_protocol(updates["protocol"])
            if updates.get("protocol") is not None
            else str(existing["protocol"])
        )
        eff_url = (
            _validate_url(updates["url"], eff_protocol)
            if "url" in updates and updates["url"] is not None
            else _validate_url(existing["url"], eff_protocol)
        )
        eff_branch = _normalize_branch(updates["branch"]) if "branch" in updates else existing.get("branch")
        eff_depth = _normalize_depth(updates["depth"]) if "depth" in updates else existing.get("depth")
        eff_paths = _normalize_paths(updates["paths"]) if "paths" in updates else list(existing.get("paths") or [])
        eff_desc = _normalize_description(updates["description"]) if "description" in updates else existing.get("description")

        _validate_package_spec(
            kind=eff_kind,
            url=eff_url,
            protocol=eff_protocol,
            branch=eff_branch,
            depth=eff_depth,
            paths=eff_paths,
        )

        clean: dict[str, Any] = {}
        if "kind" in updates and updates["kind"] is not None:
            clean["kind"] = eff_kind
        if "protocol" in updates and updates["protocol"] is not None:
            clean["protocol"] = eff_protocol
        if "url" in updates and updates["url"] is not None:
            clean["url"] = eff_url
        if "branch" in updates:
            clean["branch"] = eff_branch
        if "depth" in updates:
            clean["depth"] = eff_depth
        if "paths" in updates:
            clean["paths"] = eff_paths
        if "description" in updates:
            clean["description"] = eff_desc
        if "name" in updates:
            fallback = _derive_name(eff_url, eff_paths)
            raw_name = updates["name"]
            if raw_name is None or not str(raw_name).strip():
                clean["name"] = _normalize_name(None, fallback=fallback)
            else:
                clean["name"] = _normalize_name(raw_name, fallback=fallback)

        if not clean:
            return _public_view(existing)
        try:
            updated = await self._repo.update_owned(plugin_id, user.user_id, clean)
        except UserPluginNameTaken:
            raise _name_exists(str(clean.get("name") or existing["name"])) from None
        if updated is None:
            raise _not_found(plugin_id)
        return _public_view(updated)

    async def delete_plugin(self, user: UserContext, plugin_id: str) -> None:
        deleted = await self._repo.delete_owned(plugin_id, user.user_id)
        if deleted is None:
            raise _not_found(plugin_id)


__all__ = ["UserPluginService"]
