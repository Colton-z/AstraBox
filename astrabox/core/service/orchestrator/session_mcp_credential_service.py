"""Per-session remote MCP credential binding, rotation, revocation, and resolution.

Callers bind credentials only to remote HTTP/SSE MCP servers already declared
on the Session's Agent. Secret header values are write-only and stored in the
configured ``SecretStore`` under ``scope="session-mcp/<session_id>"``; they are
never stored in the relational table or returned by any API response.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.time_utils import parse_iso, utcnow
from astrabox.common.utils.user_context import UserContext
from astrabox.core.model import SessionState
from astrabox.core.service.orchestrator.runtime.mcp_servers import (
    USER_MCP_OWNER_USER_ID_KEY,
    USER_MCP_SERVER_ID_KEY,
    extract_mcp_server_url,
    is_in_sandbox_loopback_mcp_url,
    is_platform_mcp_server,
    is_user_personal_mcp_server,
    mcp_server_enabled,
    template_mcp_servers,
    with_owner_personal_mcp_servers,
)
from astrabox.core.service.orchestrator.vault_service import normalize_mcp_server_url
from astrabox.persistence.repository.session_mcp_credential_repository import (
    SessionMCPCredentialRepository,
)
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.seams.egress_credentials import MCPOutboundCredential
from astrabox.seams.secrets import SecretStore, secret_store_for_name

logger = get_logger(__name__)

_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_RESERVED_HEADERS = frozenset(
    {
        "connection",
        "content-length",
        "content-type",
        "forwarded",
        "host",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-astrabox-capability",
        "x-astrabox-allowed-tools",
        "x-astrabox-allowed-targets",
    }
)
_MAX_HEADERS = 16
_MAX_ALLOWED_TOOLS = 256
_MAX_TOOL_NAME_LEN = 256
_READ_ONLY_STATES = frozenset({SessionState.DELETED.value, SessionState.TERMINATED.value})


def _secret_scope(session_id: str) -> str:
    return f"session-mcp/{session_id}"


def _secret_key(credential_id: str) -> str:
    return f"{credential_id}/headers"


def _invalid(message: str) -> APIError:
    return APIError(code="SESSION_MCP_CREDENTIAL_INVALID", message=message, status_code=400)


def _validate_header_pair(name_raw: Any, value_raw: Any) -> tuple[str, str]:
    if not isinstance(name_raw, str) or not isinstance(value_raw, str):
        raise _invalid("header names and values must be strings")
    name = name_raw.strip()
    if not name or _HEADER_NAME_RE.fullmatch(name) is None:
        raise _invalid(f"invalid HTTP header name {name_raw!r}")
    if name.lower() in _RESERVED_HEADERS:
        raise _invalid(f"header {name!r} is reserved and cannot be overridden")
    value = value_raw.strip()
    if not value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise _invalid(f"header {name!r} value must be non-empty and free of control characters")
    return name, value


def _normalize_auth(auth: Any) -> tuple[str, dict[str, str]]:
    """Validate an ``auth`` payload and return ``(auth_type, headers_map)``."""
    if not isinstance(auth, Mapping):
        raise _invalid("auth must be an object")
    auth_type = str(auth.get("type") or "").strip()
    if auth_type == "static_bearer":
        token = auth.get("token")
        if not isinstance(token, str) or not token.strip():
            raise _invalid("auth.token must be a non-empty string")
        _, header_value = _validate_header_pair("Authorization", f"Bearer {token.strip()}")
        return auth_type, {"Authorization": header_value}
    if auth_type == "mcp_static_header":
        name, value = _validate_header_pair(auth.get("header_name"), auth.get("value"))
        return auth_type, {name: value}
    if auth_type == "headers":
        raw_headers = auth.get("headers")
        if not isinstance(raw_headers, Mapping) or not raw_headers:
            raise _invalid("auth.headers must be a non-empty object")
        if len(raw_headers) > _MAX_HEADERS:
            raise _invalid(f"auth.headers supports at most {_MAX_HEADERS} entries")
        normalized: dict[str, str] = {}
        seen_lower: set[str] = set()
        for k, v in raw_headers.items():
            name, value = _validate_header_pair(k, v)
            lower = name.lower()
            if lower in seen_lower:
                raise _invalid(f"duplicate header {name!r} (case-insensitive)")
            seen_lower.add(lower)
            normalized[name] = value
        return auth_type, normalized
    raise _invalid(
        "auth.type must be one of 'static_bearer', 'mcp_static_header', or 'headers'"
    )


def _normalize_allowed_tools(raw: Any) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        raise _invalid("allowed_tools must be a list of tool names")
    if not raw:
        raise _invalid("allowed_tools cannot be empty; omit it to allow all tools")
    if len(raw) > _MAX_ALLOWED_TOOLS:
        raise _invalid(f"allowed_tools supports at most {_MAX_ALLOWED_TOOLS} entries")
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise _invalid("allowed_tools entries must be strings")
        name = item.strip()
        if (
            not name
            or len(name) > _MAX_TOOL_NAME_LEN
            or "," in name
            or any(ord(ch) < 33 or ord(ch) == 127 for ch in name)
        ):
            raise _invalid(f"invalid tool name {item!r} in allowed_tools")
        if name not in seen:
            seen.add(name)
            cleaned.append(name)
    return cleaned


def _normalize_expires_at(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise _invalid("expires_at must be an ISO-8601 timestamp string")
    parsed = parse_iso(raw.strip())
    if parsed is None:
        raise _invalid("expires_at must be a valid ISO-8601 timestamp")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    if parsed <= utcnow():
        raise _invalid("expires_at must be in the future")
    return parsed.isoformat()


def _is_expired(expires_at: str | None, *, now: datetime | None = None) -> bool:
    if not expires_at:
        return False
    parsed = parse_iso(expires_at)
    if parsed is None:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    current = now or utcnow()
    return parsed <= current


def _is_read_only_session(session: Mapping[str, Any]) -> bool:
    state = str(session.get("state") or "").strip().upper()
    if state in _READ_ONLY_STATES:
        return True
    if session.get("deleted_at") is not None:
        return True
    if session.get("archived_at") is not None or bool(session.get("archived")):
        return True
    return False


def _resolve_target_server(template: Any, server_name: str) -> tuple[str, set[str]]:
    """Return ``(normalized_target_url, static_header_names_lower)`` for ``server_name``."""
    servers = template_mcp_servers(getattr(template, "mcp_servers", None))
    config = servers.get(server_name)
    if config is None or not mcp_server_enabled(config):
        raise APIError(
            code="SESSION_MCP_SERVER_NOT_FOUND",
            message=f"MCP server {server_name!r} is not enabled on this Agent",
            status_code=404,
        )
    if is_platform_mcp_server(config):
        raise _invalid(f"platform MCP server {server_name!r} does not accept caller credentials")
    if isinstance(config, Mapping) and str(config.get("command") or "").strip():
        raise _invalid(f"stdio MCP server {server_name!r} does not accept HTTP credentials")
    url = extract_mcp_server_url(config)
    if not url or is_in_sandbox_loopback_mcp_url(url):
        raise _invalid(f"MCP server {server_name!r} must be a remote http(s) MCP server")
    target_url = normalize_mcp_server_url(url)
    static_headers: set[str] = set()
    raw_headers = config.get("headers") if isinstance(config, Mapping) else None
    if isinstance(raw_headers, Mapping):
        for name in raw_headers:
            clean = str(name or "").strip().lower()
            if clean:
                static_headers.add(clean)
    return target_url, static_headers


def _public_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "credential_id": str(row["credential_id"]),
        "session_id": str(row["session_id"]),
        "server_name": str(row["server_name"]),
        "target_url": str(row["target_url"]),
        "auth_type": str(row["auth_type"]),
        "header_names": list(row.get("header_names") or ()),
        "allowed_tools": list(row["allowed_tools"]) if row.get("allowed_tools") is not None else None,
        "expires_at": row.get("expires_at"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _session_credentials_fingerprint(rows: Sequence[Mapping[str, Any]]) -> str:
    payload = [
        {
            "credential_id": str(r["credential_id"]),
            "target_url": str(r["target_url"]),
            "updated_at": str(r.get("updated_at") or ""),
        }
        for r in sorted(rows, key=lambda item: str(item.get("server_name") or ""))
    ]
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True)
class NormalizedSessionMCPBinding:
    server_name: str
    target_url: str
    auth_type: str
    headers: Mapping[str, str] = field(repr=False)
    allowed_tools: tuple[str, ...] | None = None
    expires_at: str | None = None


@dataclass(frozen=True)
class ResolvedGatewayMCPCredential:
    session_id: str
    server_name: str
    target_url: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    allowed_tools: tuple[str, ...] | None = None


class SessionMCPCredentialService:
    """Manages per-session remote MCP credentials backed by ``SecretStore``."""

    def __init__(
        self,
        *,
        repo: SessionMCPCredentialRepository | None = None,
        sessions_repo: SessionRepository | None = None,
        secret_store: SecretStore | None = None,
        agent_config: Any | None = None,
    ) -> None:
        self._repo = repo or SessionMCPCredentialRepository()
        self._sessions_repo = sessions_repo or SessionRepository()
        self._secret_store = secret_store
        self._agent_config = agent_config

    def _store(self) -> SecretStore:
        return self._secret_store if self._secret_store is not None else secret_store_for_name(None)

    def _config_service(self) -> Any:
        if self._agent_config is not None:
            return self._agent_config
        from astrabox.core.service.orchestrator.service_registry import get_platform_service

        return get_platform_service()._agent_config

    async def _must_get_owned_session(self, user: UserContext, session_id: str) -> dict[str, Any]:
        get_owned = getattr(self._sessions_repo, "get_owned_session", None)
        if callable(get_owned):
            session = await get_owned(session_id, user.user_id)
        else:
            session = await self._sessions_repo.get_session(session_id)
            if session is not None and str(session.get("user_id") or "") != user.user_id:
                session = None
        if not isinstance(session, Mapping):
            raise APIError(
                code="SESSION_NOT_FOUND",
                message=f"session {session_id!r} not found",
                status_code=404,
            )
        return dict(session)

    async def _resolve_template(self, session: Mapping[str, Any]) -> Any:
        template = await self._config_service().resolve_session_harness(dict(session))
        if template is None:
            raise APIError(
                code="SESSION_MCP_SERVER_NOT_FOUND",
                message="the session's Agent configuration is unavailable",
                status_code=404,
            )
        return template

    def validate_binding_for_template(
        self,
        template: Any,
        server_name: str,
        *,
        auth: Any,
        allowed_tools: Any = None,
        expires_at: Any = None,
    ) -> NormalizedSessionMCPBinding:
        """Validate one binding against an Agent template without persisting anything."""
        clean_name = str(server_name or "").strip()
        if not clean_name:
            raise _invalid("server_name is required")
        target_url, static_headers = _resolve_target_server(template, clean_name)
        auth_type, headers = _normalize_auth(auth)
        conflicts = sorted(name for name in headers if name.lower() in static_headers)
        if conflicts:
            raise APIError(
                code="VAULT_CREDENTIAL_CONFLICT",
                message=(
                    f"MCP server {clean_name!r} already declares static headers "
                    f"that conflict with caller-supplied headers: {', '.join(conflicts)}"
                ),
                status_code=409,
            )
        norm_tools = _normalize_allowed_tools(allowed_tools)
        norm_expires = _normalize_expires_at(expires_at)
        return NormalizedSessionMCPBinding(
            server_name=clean_name,
            target_url=target_url,
            auth_type=auth_type,
            headers=headers,
            allowed_tools=tuple(norm_tools) if norm_tools is not None else None,
            expires_at=norm_expires,
        )

    def validate_bindings_for_template(
        self,
        template: Any,
        bindings: Mapping[str, Mapping[str, Any]] | None,
    ) -> list[NormalizedSessionMCPBinding]:
        if not bindings:
            return []
        validated: list[NormalizedSessionMCPBinding] = []
        for server_name, payload in bindings.items():
            if not isinstance(payload, Mapping):
                raise _invalid(f"mcp_credentials[{server_name!r}] must be an object")
            validated.append(
                self.validate_binding_for_template(
                    template,
                    server_name,
                    auth=payload.get("auth"),
                    allowed_tools=payload.get("allowed_tools"),
                    expires_at=payload.get("expires_at"),
                )
            )
        return validated

    async def apply_validated_bindings(
        self,
        user: UserContext,
        session_id: str,
        bindings: Sequence[NormalizedSessionMCPBinding],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for binding in bindings:
            results.append(await self._persist_binding(user.user_id, session_id, binding))
        return results

    async def _persist_binding(
        self,
        user_id: str,
        session_id: str,
        binding: NormalizedSessionMCPBinding,
    ) -> dict[str, Any]:
        import uuid

        credential_id = f"smc_{uuid.uuid4().hex}"
        scope = _secret_scope(session_id)
        key = _secret_key(credential_id)
        store = self._store()
        await store.put(
            scope=scope,
            key=key,
            value=json.dumps(dict(binding.headers), separators=(",", ":")),
        )
        try:
            saved, replaced_id = await self._repo.upsert(
                session_id=session_id,
                user_id=user_id,
                server_name=binding.server_name,
                target_url=binding.target_url,
                auth_type=binding.auth_type,
                header_names=sorted(binding.headers.keys()),
                allowed_tools=list(binding.allowed_tools) if binding.allowed_tools is not None else None,
                expires_at=binding.expires_at,
                credential_id=credential_id,
            )
        except Exception:
            try:
                await store.delete(scope=scope, key=key)
            except Exception:
                logger.warning("failed cleaning up orphaned session MCP secret scope=%s key=%s", scope, key)
            raise
        if replaced_id:
            try:
                await store.delete(scope=scope, key=_secret_key(replaced_id))
            except Exception:
                logger.warning(
                    "failed deleting replaced session MCP secret session=%s credential=%s",
                    session_id,
                    replaced_id,
                )
        return _public_view(saved)

    async def bind(
        self,
        user: UserContext,
        session_id: str,
        server_name: str,
        *,
        auth: Any,
        allowed_tools: Any = None,
        expires_at: Any = None,
    ) -> dict[str, Any]:
        session = await self._must_get_owned_session(user, session_id)
        if _is_read_only_session(session):
            raise APIError(
                code="SESSION_READ_ONLY",
                message="cannot modify MCP credentials on an ended or deleted session",
                status_code=409,
            )
        template = await self._resolve_template(session)
        binding = self.validate_binding_for_template(
            template,
            server_name,
            auth=auth,
            allowed_tools=allowed_tools,
            expires_at=expires_at,
        )
        return await self._persist_binding(user.user_id, session_id, binding)

    async def list_for_session(self, user: UserContext, session_id: str) -> list[dict[str, Any]]:
        await self._must_get_owned_session(user, session_id)
        rows = await self._repo.list_for_session(session_id)
        return [_public_view(row) for row in rows]

    async def revoke(self, user: UserContext, session_id: str, server_name: str) -> None:
        await self._must_get_owned_session(user, session_id)
        removed = await self._repo.delete_by_session_and_server(session_id, server_name)
        if removed is None:
            raise APIError(
                code="SESSION_MCP_CREDENTIAL_NOT_FOUND",
                message=f"no session MCP credential bound for server {server_name!r}",
                status_code=404,
            )
        try:
            await self._store().delete(
                scope=_secret_scope(session_id),
                key=_secret_key(str(removed["credential_id"])),
            )
        except Exception:
            logger.warning(
                "failed deleting session MCP secret session=%s credential=%s",
                session_id,
                removed["credential_id"],
                exc_info=True,
            )

    async def purge_for_session(self, session_id: str) -> None:
        """Delete all metadata rows and SecretStore payloads for ``session_id``."""
        try:
            await self._repo.delete_for_session(session_id)
        except Exception:
            logger.warning("failed deleting session MCP credential rows session=%s", session_id, exc_info=True)
        try:
            await self._store().purge_scope(scope=_secret_scope(session_id))
        except Exception:
            logger.warning("failed purging session MCP secret scope session=%s", session_id, exc_info=True)

    async def _load_headers(self, session_id: str, credential_id: str) -> dict[str, str] | None:
        raw = await self._store().get(scope=_secret_scope(session_id), key=_secret_key(credential_id))
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            logger.warning("corrupted session MCP secret payload session=%s credential=%s", session_id, credential_id)
            return None
        if not isinstance(data, Mapping):
            return None
        return {str(k): str(v) for k, v in data.items()}

    async def resolve_for_session(
        self,
        session_id: str,
        target_urls: Sequence[str] | None = None,
    ) -> tuple[list[MCPOutboundCredential], str]:
        """Resolve active session MCP credentials for Egress Vault injection.

        Returns ``(credentials, fingerprint)`` where ``fingerprint`` changes on
        every bind, rotation, or revocation so Vault binding names rotate cleanly.
        """
        rows = await self._repo.list_for_session(session_id)
        now = utcnow()
        active_rows = [row for row in rows if not _is_expired(row.get("expires_at"), now=now)]
        fingerprint = _session_credentials_fingerprint(active_rows) if active_rows else ""
        if not active_rows:
            return [], ""
        wanted = (
            {normalize_mcp_server_url(url) for url in target_urls if url}
            if target_urls is not None
            else None
        )
        credentials: list[MCPOutboundCredential] = []
        for row in active_rows:
            target = str(row["target_url"])
            if wanted is not None and target not in wanted:
                continue
            headers = await self._load_headers(session_id, str(row["credential_id"]))
            if not headers:
                continue
            credentials.append(
                MCPOutboundCredential(
                    credential_id=str(row["credential_id"]),
                    target_url=target,
                    headers=headers,
                )
            )
        return credentials, fingerprint

    async def resolve_for_gateway(
        self,
        session_id: str,
        server_name: str,
        *,
        vault_service: Any | None = None,
        user_mcp_service: Any | None = None,
    ) -> ResolvedGatewayMCPCredential | None:
        """Resolve upstream headers and optional tool allowlist for AgentGateway.

        Precedence: active session-scoped credential overrides the session
        owner's personal MCP credential and the Session's bound Admin Vault
        credential for the same target URL. Returns ``None`` when the session
        is missing, read-only, or the server is not an enabled remote MCP
        server on the Agent or owned by the session owner.
        """
        session = await self._sessions_repo.get_session(session_id)
        if not isinstance(session, Mapping) or _is_read_only_session(session):
            return None
        owner_user_id = str(session.get("user_id") or "").strip()
        template = await self._resolve_template(session)
        template = await with_owner_personal_mcp_servers(
            template, user_id=owner_user_id, service=user_mcp_service
        )
        try:
            target_url, _ = _resolve_target_server(template, server_name)
        except APIError:
            return None

        row = await self._repo.get_by_session_and_server(session_id, server_name)
        headers: dict[str, str] = {}
        allowed_tools: tuple[str, ...] | None = None
        if row is not None and not _is_expired(row.get("expires_at")):
            loaded = await self._load_headers(session_id, str(row["credential_id"]))
            if loaded:
                headers = loaded
            if row.get("allowed_tools") is not None:
                allowed_tools = tuple(str(t) for t in row["allowed_tools"])

        server_cfg = template_mcp_servers(getattr(template, "mcp_servers", None)).get(
            server_name
        )
        if not headers and owner_user_id:
            from astrabox.core.service.orchestrator.user_mcp_server_service import (
                UserMCPServerService,
            )

            umcp = (
                user_mcp_service
                if user_mcp_service is not None
                else UserMCPServerService()
            )
            if (
                is_user_personal_mcp_server(server_cfg)
                and str(server_cfg.get(USER_MCP_OWNER_USER_ID_KEY) or "") == owner_user_id
            ):
                personal_headers = await umcp.resolve_headers_by_id(
                    owner_user_id, str(server_cfg[USER_MCP_SERVER_ID_KEY])
                )
                if personal_headers:
                    headers = {str(k): str(v) for k, v in personal_headers.items()}
            if not headers:
                matched_personal = await umcp.resolve_credentials_for_user(
                    owner_user_id, [target_url]
                )
                if matched_personal:
                    headers = {
                        str(k): str(v) for k, v in matched_personal[0].headers.items()
                    }

        if not headers:
            vault_ids = session.get("vault_ids")
            if isinstance(vault_ids, list) and vault_ids:
                from astrabox.core.service.orchestrator.vault_service import VaultService

                vs = vault_service if vault_service is not None else VaultService()
                matched = await vs.resolve_mcp_credentials(
                    [str(v).strip() for v in vault_ids if str(v or "").strip()],
                    [target_url],
                )
                if matched:
                    headers = {str(k): str(v) for k, v in matched[0].headers.items()}

        return ResolvedGatewayMCPCredential(
            session_id=session_id,
            server_name=server_name,
            target_url=target_url,
            headers=headers,
            allowed_tools=allowed_tools,
        )
