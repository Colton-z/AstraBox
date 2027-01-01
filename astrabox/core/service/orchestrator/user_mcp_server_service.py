"""Self-serve personal remote MCP server management and runtime credential resolution.

Every signed-in user manages their own remote HTTP/SSE MCP servers under
``/api/v1/me/mcp-servers``. Metadata is stored in ``user_mcp_servers`` strictly
scoped by ``owner_user_id``; authentication secrets (Bearer token or custom
header value) are write-only and encrypted in ``SecretStore`` under
``scope="user-mcp/<owner_user_id>"`` and ``key="<server_id>/secret"``.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import uuid
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext, default_org_id
from astrabox.core.service.orchestrator.mcp_registry_service import (
    _MCP_NAME_RE,
    _TRANSPORT_ALIASES,
)
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    PLATFORM_RESERVED_MCP_NAMES,
)
from astrabox.core.service.orchestrator.session_mcp_credential_service import (
    _validate_header_pair,
)
from astrabox.persistence.repository.user_mcp_server_repository import (
    UserMCPServerNameTaken,
    UserMCPServerRepository,
)
from astrabox.seams.egress_credentials import MCPOutboundCredential
from astrabox.seams.secrets import SecretStore, secret_store_for_name

logger = get_logger(__name__)

MCP_GATEWAY_ALLOW_PRIVATE_TARGETS_ENV = "ASTRABOX_MCP_GATEWAY_ALLOW_PRIVATE_TARGETS"
_AUTH_TYPES = frozenset({"none", "bearer", "header"})
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_DISALLOWED_HOSTNAMES = frozenset(
    {
        "localhost",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "host.docker.internal",
    }
)
_DISALLOWED_HOST_SUFFIXES = (".local", ".localhost", ".internal", ".cluster.local")


def _secret_scope(owner_user_id: str) -> str:
    return f"user-mcp/{owner_user_id}"


def _secret_key(server_id: str) -> str:
    return f"{server_id}/secret"


def _invalid(message: str) -> APIError:
    return APIError(code="INVALID_REQUEST", message=message, status_code=400)


def _not_found(server_id: str) -> APIError:
    return APIError(
        code="USER_MCP_SERVER_NOT_FOUND",
        message=f"personal MCP server '{server_id}' not found",
        status_code=404,
    )


def _name_exists(name: str) -> APIError:
    return APIError(
        code="USER_MCP_SERVER_NAME_EXISTS",
        message=f"a personal MCP server named '{name}' already exists",
        status_code=409,
    )


def _allow_private_targets() -> bool:
    return str(os.getenv(MCP_GATEWAY_ALLOW_PRIVATE_TARGETS_ENV, "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip_obj.version == 6 and ip_obj.ipv4_mapped is not None:
        return _is_disallowed_ip(ip_obj.ipv4_mapped)
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or (ip_obj.version == 4 and ip_obj in _CGNAT_NETWORK)
    )


def validate_user_mcp_url(raw: Any, *, allow_private: bool | None = None) -> str:
    """Validate and normalize a user-supplied remote MCP URL with SSRF checks."""
    value = str(raw or "").strip()
    if not value:
        raise _invalid("url must not be empty")
    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise _invalid("url must be an absolute http or https URL")
    if parsed.username is not None or parsed.password is not None:
        raise _invalid("url must not contain embedded credentials")
    if parsed.fragment:
        raise _invalid("url must not contain a fragment")
    try:
        port = parsed.port
    except ValueError as exc:
        raise _invalid("url has an invalid port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise _invalid("url port must be between 1 and 65535")

    host = str(parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise _invalid("url must include a hostname")

    permit_private = _allow_private_targets() if allow_private is None else bool(allow_private)
    if not permit_private:
        try:
            literal_ip = ipaddress.ip_address(host)
        except ValueError:
            literal_ip = None

        if literal_ip is not None:
            if _is_disallowed_ip(literal_ip):
                raise _invalid(
                    "url address is not allowed; private, loopback, link-local, and metadata IPs are blocked"
                )
        else:
            if (
                host in _DISALLOWED_HOSTNAMES
                or host.endswith(_DISALLOWED_HOST_SUFFIXES)
                or "." not in host
            ):
                raise _invalid(
                    "url host is not allowed; private, loopback, internal, and metadata hosts are blocked"
                )
            effective_port = port or (443 if scheme == "https" else 80)
            try:
                infos = socket.getaddrinfo(host, effective_port, type=socket.SOCK_STREAM)
            except OSError:
                infos = []
            for info in infos:
                addr = str(info[4][0] or "").split("%", 1)[0]
                try:
                    resolved_ip = ipaddress.ip_address(addr)
                except ValueError:
                    continue
                if _is_disallowed_ip(resolved_ip):
                    raise _invalid(
                        "url host resolves to a disallowed private, loopback, link-local, or metadata IP"
                    )

    host_token = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    netloc = host_token if port in {None, default_port} else f"{host_token}:{port}"
    return urlunsplit((scheme, netloc, parsed.path or "", parsed.query, ""))


def _normalize_name(raw: Any) -> str:
    name = str(raw or "").strip()
    if not _MCP_NAME_RE.fullmatch(name):
        raise _invalid(
            "name must be 1-63 characters using letters, numbers, '.', '_' or '-'"
        )
    if name in PLATFORM_RESERVED_MCP_NAMES:
        raise _invalid(f"name '{name}' is reserved by the platform")
    return name


def _normalize_description(raw: Any) -> str | None:
    if raw is None:
        return None
    value = str(raw).strip()
    if len(value) > 500:
        raise _invalid("description must be 500 characters or fewer")
    return value or None


def _normalize_transport(raw: Any) -> str:
    transport = _TRANSPORT_ALIASES.get(str(raw or "").strip().lower())
    if transport is None:
        raise _invalid("transport must be 'streamable_http' or 'sse'")
    return transport


def _normalize_auth_type(raw: Any) -> str:
    auth_type = str(raw or "none").strip().lower()
    if auth_type not in _AUTH_TYPES:
        raise _invalid("auth_type must be 'none', 'bearer', or 'header'")
    return auth_type


def _normalize_header_name(auth_type: str, header_name: Any) -> str | None:
    if auth_type != "header":
        return None
    name, _ = _validate_header_pair(header_name, "placeholder")
    return name


def _normalize_secret(auth_type: str, header_name: str | None, secret: Any) -> str:
    if not isinstance(secret, str) or not secret.strip():
        raise _invalid(f"secret is required when auth_type is '{auth_type}'")
    clean = secret.strip()
    if auth_type == "bearer":
        _validate_header_pair("Authorization", f"Bearer {clean}")
    else:
        _validate_header_pair(header_name or "", clean)
    return clean


def _public_view(row: Mapping[str, Any]) -> dict[str, Any]:
    auth_type = str(row.get("auth_type") or "none")
    return {
        "server_id": str(row["server_id"]),
        "org_id": str(row["org_id"]),
        "owner_user_id": str(row["owner_user_id"]),
        "name": str(row["name"]),
        "url": str(row["url"]),
        "transport": str(row["transport"]),
        "auth_type": auth_type,
        "header_name": row.get("header_name"),
        "has_secret": auth_type in {"bearer", "header"},
        "description": row.get("description"),
        "enabled": bool(row.get("enabled", True)),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _headers_from_secret(row: Mapping[str, Any], secret_value: str) -> dict[str, str]:
    auth_type = str(row.get("auth_type") or "none")
    if auth_type == "bearer":
        return {"Authorization": f"Bearer {secret_value}"}
    if auth_type == "header":
        header_name = str(row.get("header_name") or "").strip()
        if header_name:
            return {header_name: secret_value}
    return {}


class UserMCPServerService:
    """Manage user-owned remote MCP servers and resolve their egress credentials."""

    def __init__(
        self,
        *,
        repo: UserMCPServerRepository | None = None,
        secret_store: SecretStore | None = None,
    ) -> None:
        self._repo = repo or UserMCPServerRepository()
        self._secret_store = secret_store

    def _store(self) -> SecretStore:
        return (
            self._secret_store
            if self._secret_store is not None
            else secret_store_for_name(None)
        )

    @staticmethod
    def _org_id(user: UserContext) -> str:
        return str(getattr(user, "org_id", None) or "").strip() or default_org_id()

    async def list_servers(self, user: UserContext) -> list[dict[str, Any]]:
        rows = await self._repo.list_for_user(user.user_id)
        return [_public_view(row) for row in rows]

    async def list_enabled_for_user(self, owner_user_id: str) -> list[dict[str, Any]]:
        owner = str(owner_user_id or "").strip()
        if not owner:
            return []
        return await self._repo.list_for_user(owner, enabled_only=True)

    async def create_server(
        self,
        user: UserContext,
        *,
        name: str,
        url: str,
        transport: str = "streamable_http",
        auth_type: str = "none",
        header_name: str | None = None,
        secret: str | None = None,
        description: str | None = None,
        enabled: bool = True,
    ) -> dict[str, Any]:
        normalized_name = _normalize_name(name)
        normalized_url = validate_user_mcp_url(url)
        normalized_transport = _normalize_transport(transport)
        normalized_auth_type = _normalize_auth_type(auth_type)
        normalized_header = _normalize_header_name(normalized_auth_type, header_name)
        normalized_description = _normalize_description(description)

        clean_secret: str | None = None
        if normalized_auth_type == "none":
            if secret is not None and str(secret).strip():
                raise _invalid("secret must be omitted when auth_type is 'none'")
        else:
            clean_secret = _normalize_secret(
                normalized_auth_type, normalized_header, secret
            )

        server_id = f"umcp_{uuid.uuid4().hex}"
        owner = user.user_id
        scope = _secret_scope(owner)
        key = _secret_key(server_id)
        store = self._store()

        if clean_secret is not None:
            await store.put(
                scope=scope,
                key=key,
                value=json.dumps({"secret": clean_secret}, separators=(",", ":")),
            )
        try:
            doc = await self._repo.create(
                {
                    "server_id": server_id,
                    "org_id": self._org_id(user),
                    "owner_user_id": owner,
                    "name": normalized_name,
                    "url": normalized_url,
                    "transport": normalized_transport,
                    "auth_type": normalized_auth_type,
                    "header_name": normalized_header,
                    "description": normalized_description,
                    "enabled": bool(enabled),
                }
            )
        except UserMCPServerNameTaken:
            if clean_secret is not None:
                await self._safe_delete_secret(store, scope, key)
            raise _name_exists(normalized_name) from None
        except Exception:
            if clean_secret is not None:
                await self._safe_delete_secret(store, scope, key)
            raise
        return _public_view(doc)

    async def update_server(
        self,
        user: UserContext,
        server_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        target = str(server_id or "").strip()
        if not target:
            raise _not_found(target)
        current = await self._repo.get_owned(target, user.user_id)
        if current is None:
            raise _not_found(target)

        clean: dict[str, Any] = {}
        if "name" in updates:
            clean["name"] = _normalize_name(updates.get("name"))
        if "url" in updates:
            clean["url"] = validate_user_mcp_url(updates.get("url"))
        if "transport" in updates:
            clean["transport"] = _normalize_transport(updates.get("transport"))
        if "description" in updates:
            clean["description"] = _normalize_description(updates.get("description"))
        if "enabled" in updates:
            if not isinstance(updates.get("enabled"), bool):
                raise _invalid("enabled must be true or false")
            clean["enabled"] = updates["enabled"]

        old_auth_type = str(current.get("auth_type") or "none")
        new_auth_type = (
            _normalize_auth_type(updates.get("auth_type"))
            if "auth_type" in updates
            else old_auth_type
        )
        secret_supplied = "secret" in updates and updates.get("secret") is not None
        raw_secret = updates.get("secret") if secret_supplied else None
        if secret_supplied and not isinstance(raw_secret, str):
            raise _invalid("secret must be a string")
        has_non_empty_secret = isinstance(raw_secret, str) and bool(raw_secret.strip())

        if new_auth_type == "none":
            if has_non_empty_secret:
                raise _invalid("secret must be omitted when auth_type is 'none'")
            new_header_name: str | None = None
        else:
            candidate_header = (
                updates.get("header_name")
                if "header_name" in updates
                else current.get("header_name")
            )
            new_header_name = _normalize_header_name(new_auth_type, candidate_header)
            if new_auth_type != old_auth_type and not has_non_empty_secret:
                raise _invalid(
                    f"secret is required when changing auth_type to '{new_auth_type}'"
                )

        if "auth_type" in updates or new_auth_type != old_auth_type:
            clean["auth_type"] = new_auth_type
        if (
            "header_name" in updates
            or new_header_name != current.get("header_name")
        ):
            clean["header_name"] = new_header_name

        new_secret_to_write: str | None = None
        delete_secret = False
        if new_auth_type == "none" and old_auth_type != "none":
            delete_secret = True
        elif has_non_empty_secret:
            new_secret_to_write = _normalize_secret(
                new_auth_type, new_header_name, raw_secret
            )
        elif secret_supplied and not has_non_empty_secret and new_auth_type != "none":
            raise _invalid("secret must not be empty")

        if not clean and new_secret_to_write is None and not delete_secret:
            raise _invalid("provide at least one field to update")

        scope = _secret_scope(user.user_id)
        key = _secret_key(target)
        store = self._store()
        previous_raw: str | None = None
        if new_secret_to_write is not None:
            previous_raw = await store.get(scope=scope, key=key)
            await store.put(
                scope=scope,
                key=key,
                value=json.dumps({"secret": new_secret_to_write}, separators=(",", ":")),
            )

        try:
            updated = await self._repo.update_owned(target, user.user_id, clean)
        except UserMCPServerNameTaken:
            if new_secret_to_write is not None:
                await self._restore_secret(store, scope, key, previous_raw)
            raise _name_exists(
                str(clean.get("name") or current.get("name") or "")
            ) from None
        except Exception:
            if new_secret_to_write is not None:
                await self._restore_secret(store, scope, key, previous_raw)
            raise

        if updated is None:
            if new_secret_to_write is not None:
                await self._restore_secret(store, scope, key, previous_raw)
            raise _not_found(target)

        if delete_secret:
            await self._safe_delete_secret(store, scope, key)
        return _public_view(updated)

    async def delete_server(self, user: UserContext, server_id: str) -> None:
        target = str(server_id or "").strip()
        removed = await self._repo.delete_owned(target, user.user_id) if target else None
        if removed is None:
            raise _not_found(target)
        await self._safe_delete_secret(
            self._store(), _secret_scope(user.user_id), _secret_key(target)
        )

    async def _load_secret(self, owner_user_id: str, server_id: str) -> str | None:
        raw = await self._store().get(
            scope=_secret_scope(owner_user_id),
            key=_secret_key(server_id),
        )
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            logger.warning(
                "corrupted personal MCP secret payload server=%s",
                server_id,
            )
            return None
        if not isinstance(data, Mapping):
            return None
        secret_value = data.get("secret")
        if isinstance(secret_value, str) and secret_value:
            return secret_value
        return None

    async def resolve_headers_by_id(
        self, owner_user_id: str, server_id: str
    ) -> dict[str, str]:
        owner = str(owner_user_id or "").strip()
        target = str(server_id or "").strip()
        if not owner or not target:
            return {}
        row = await self._repo.get_owned(target, owner)
        if row is None or not row.get("enabled", True):
            return {}
        if str(row.get("auth_type") or "none") == "none":
            return {}
        secret_value = await self._load_secret(owner, target)
        if not secret_value:
            return {}
        return _headers_from_secret(row, secret_value)

    async def resolve_credentials_for_user(
        self,
        owner_user_id: str,
        target_urls: Sequence[str] | None = None,
    ) -> list[MCPOutboundCredential]:
        owner = str(owner_user_id or "").strip()
        if not owner:
            return []
        from astrabox.core.service.orchestrator.vault_service import (
            normalize_mcp_server_url,
        )

        rows = await self._repo.list_for_user(owner, enabled_only=True)
        if not rows:
            return []
        wanted = (
            {normalize_mcp_server_url(url) for url in target_urls if url}
            if target_urls is not None
            else None
        )
        credentials: list[MCPOutboundCredential] = []
        for row in rows:
            if str(row.get("auth_type") or "none") == "none":
                continue
            try:
                norm_url = normalize_mcp_server_url(str(row["url"]))
            except APIError:
                continue
            if wanted is not None and norm_url not in wanted:
                continue
            secret_value = await self._load_secret(owner, str(row["server_id"]))
            if not secret_value:
                continue
            headers = _headers_from_secret(row, secret_value)
            if not headers:
                continue
            credentials.append(
                MCPOutboundCredential(
                    credential_id=str(row["server_id"]),
                    target_url=norm_url,
                    headers=headers,
                )
            )
        return credentials

    @staticmethod
    async def _safe_delete_secret(store: SecretStore, scope: str, key: str) -> None:
        try:
            await store.delete(scope=scope, key=key)
        except Exception:
            logger.warning(
                "failed deleting personal MCP secret scope=%s key=%s",
                scope,
                key,
                exc_info=True,
            )

    @classmethod
    async def _restore_secret(
        cls, store: SecretStore, scope: str, key: str, previous_raw: str | None
    ) -> None:
        if previous_raw is None:
            await cls._safe_delete_secret(store, scope, key)
            return
        try:
            await store.put(scope=scope, key=key, value=previous_raw)
        except Exception:
            logger.warning(
                "failed restoring personal MCP secret scope=%s key=%s",
                scope,
                key,
                exc_info=True,
            )


__all__ = [
    "MCP_GATEWAY_ALLOW_PRIVATE_TARGETS_ENV",
    "UserMCPServerService",
    "validate_user_mcp_url",
]
