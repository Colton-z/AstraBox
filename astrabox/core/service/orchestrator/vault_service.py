"""Administrator-managed credential stores for agent sessions.

Mirrors the Claude Managed Agents vault semantics on the self-hosted runtime:

* A **vault** is an organization-scoped collection of credentials maintained by
  administrators. Agent and Assistant management binds Vaults ahead of time;
  conversation callers never see or choose ``vault_ids``. Where several bound
  Vaults carry a matching credential, the **first vault with a match wins**.
* **Credential types** (the ``auth.type`` field):
  - ``mcp_oauth`` — OAuth for an MCP server (keyed by immutable
    ``mcp_server_url``), with optional automatic refresh (token endpoint +
    client id + auth method); the access token is refreshed on use when expired.
  - ``static_bearer`` — a fixed bearer token for an MCP server (same key).
  - ``mcp_static_header`` — a fixed value for one named MCP request header
    (same key), for services that authenticate with headers such as
    ``apikey`` instead of ``Authorization``.
  - ``environment_variable`` — a secret keyed by immutable ``secret_name``,
    delivered the way its immutable ``delivery`` names. ``substitution`` (the
    default) is scoped by ``networking.allowed_hosts`` and
    ``injection_location`` (header/body) and requires a sandbox backend with
    egress credential substitution
    (``SandboxProvider.supports_egress_credential_injection``). ``header``
    replaces the placeholder only inside ``header_name`` on requests to the
    declared hosts and requires
    ``SandboxProvider.supports_header_placeholder_credentials``. A Session
    whose backend cannot deliver it fails before sandbox allocation instead of
    shipping the secret into the sandbox.
* **Structural secrecy**: sensitive values never live in metadata rows and are
  never returned by any API (write-only). MCP credentials are written to the
  sandbox egress sidecar, which attaches the resolved request headers only to
  the matching destination, so the sandbox and model context never hold them.
* **Lifecycle**: key fields are immutable after create (rotate by archiving and
  re-creating); secret payloads and descriptive fields are mutable;
  ``injection_location`` updates merge per-field. **Archive** purges secret
  payloads from the secret store but keeps the metadata for audit; **delete**
  removes everything. A running engine re-resolves MCP credentials before its
  next root input, so rotation does not require a sandbox restart.

Storage split: metadata in :class:`VaultRepository`; values in the
:class:`astrabox.seams.secrets.SecretStore` (``local`` encrypted-at-rest by
default; an enterprise store plugs in at the ``astrabox.providers.secrets``
entry-point group). A change to both is one transaction when the store keeps
its values in the platform database; see :meth:`VaultService._secret_change`
for a store that does not.
"""

from __future__ import annotations

import asyncio
import re
import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from astrabox.persistence.repository.vault_repository import (
    CredentialKeyTaken,
    CredentialLimitReached,
    VaultArchived,
    VaultInUse,
    VaultNotFound,
    VaultRepository,
    new_credential_id,
)
from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.time_utils import parse_iso, utcnow
from astrabox.common.utils.user_context import UserContext, default_org_id
from astrabox.core.service.secret_changes import SecretStoreChange, prepare_secret_change
from astrabox.seams.egress_credentials import (
    ACCESS_TOKEN_RENEWAL_WINDOW_S,
    DELIVERY_HEADER,
    DELIVERY_SUBSTITUTION,
    EgressCredential,
    HTTPBasicEgressCredential,
    HTTPBasicEgressCredentialSet,
    MCPOutboundCredential,
    mint_placeholder,
)
from astrabox.seams.secrets import SecretStore, secret_store_for_name

logger = get_logger(__name__)

_REFRESH_HTTP_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def _refresh_http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _REFRESH_HTTP_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=httpx.Timeout(_REFRESH_TIMEOUT_S, connect=10.0))
        _REFRESH_HTTP_CLIENTS[loop] = client
    return client


async def _fetch_store_secrets(
    store: SecretStore,
    requests: Sequence[tuple[str, str]],
) -> dict[tuple[str, str], str | None]:
    """Resolve ``(scope, key)`` pairs using batched ``get_many`` per scope when supported."""
    if not requests:
        return {}
    by_scope: dict[str, list[str]] = {}
    for scope, key in requests:
        keys = by_scope.setdefault(scope, [])
        if key not in keys:
            keys.append(key)
    get_many = getattr(store, "get_many", None)
    results: dict[tuple[str, str], str | None] = {}
    if callable(get_many):
        scope_items = list(by_scope.items())
        fetched = await asyncio.gather(*(get_many(scope=s, keys=ks) for s, ks in scope_items))
        for (scope, keys), mapping in zip(scope_items, fetched, strict=True):
            for key in keys:
                results[(scope, key)] = mapping.get(key)
        return results
    values = await asyncio.gather(*(store.get(scope=s, key=k) for s, k in requests))
    for pair, value in zip(requests, values, strict=True):
        results[pair] = value
    return results

MAX_CREDENTIALS_PER_VAULT = 20

#: Credential auth types (mirrors the managed-agents vault vocabulary).
AUTH_TYPE_MCP_OAUTH = "mcp_oauth"
AUTH_TYPE_STATIC_BEARER = "static_bearer"
AUTH_TYPE_MCP_STATIC_HEADER = "mcp_static_header"
AUTH_TYPE_ENVIRONMENT_VARIABLE = "environment_variable"
AUTH_TYPE_HTTP_BASIC = "http_basic"
_MCP_AUTH_TYPES = (
    AUTH_TYPE_MCP_OAUTH,
    AUTH_TYPE_STATIC_BEARER,
    AUTH_TYPE_MCP_STATIC_HEADER,
)
_ALL_AUTH_TYPES = (*_MCP_AUTH_TYPES, AUTH_TYPE_ENVIRONMENT_VARIABLE, AUTH_TYPE_HTTP_BASIC)
_EGRESS_AUTH_TYPES = (AUTH_TYPE_ENVIRONMENT_VARIABLE, AUTH_TYPE_HTTP_BASIC)

#: OAuth refresh auth methods.
_REFRESH_AUTH_METHODS = ("client_secret_basic", "client_secret_post", "none")

#: The grants an ``environment_variable`` credential can obtain its value by.
_TOKEN_GRANT_TYPES = ("password", "client_credentials")

#: Seconds before its expiry at which an access token is renewed.
_EXPIRY_SKEW_SECONDS = ACCESS_TOKEN_RENEWAL_WINDOW_S

#: Bound on one token-endpoint exchange, connection included.
_REFRESH_TIMEOUT_S = 30.0

#: How long a refresh claim lasts. It exceeds :data:`_REFRESH_TIMEOUT_S` with
#: room to record the result, so a claim held by a live refresh never lapses
#: under it; one held by a crashed replica lapses after this.
_REFRESH_CLAIM_S = 60.0

#: How often a caller waiting on another replica's refresh re-reads the
#: credential. The exchange it waits on usually takes well under a second.
_REFRESH_POLL_S = 0.25

_HTTP_METHOD = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_HTTP_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_FORBIDDEN_STATIC_HEADERS = frozenset(
    {
        "authorization",
        "connection",
        "content-length",
        "host",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_MAX_REQUEST_MATCH_VALUES = 50

#: ``environment_variable`` delivery modes; ``egress_credentials`` states each contract.
_ENV_DELIVERIES = (DELIVERY_SUBSTITUTION, DELIVERY_HEADER)
#: Substitution rules that header delivery does not honour. Each is refused
#: when present, so a request limit an administrator wrote cannot be dropped.
_SUBSTITUTION_ONLY_FIELDS = ("injection_location", "allowed_requests", "allow_insecure_http")
_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

#: Secret-store field slots per credential type (everything sensitive).
_SECRET_FIELDS = {
    AUTH_TYPE_MCP_OAUTH: ("access_token", "refresh_token", "client_secret"),
    AUTH_TYPE_STATIC_BEARER: ("token",),
    AUTH_TYPE_MCP_STATIC_HEADER: ("value",),
    AUTH_TYPE_ENVIRONMENT_VARIABLE: ("secret_value", "access_token", "password", "client_secret"),
    AUTH_TYPE_HTTP_BASIC: ("password",),
}


def _invalid(message: str) -> APIError:
    return APIError(code="INVALID_REQUEST", message=message, status_code=400)


def _not_found(kind: str, ident: str) -> APIError:
    return APIError(code=f"{kind.upper()}_NOT_FOUND", message=f"{kind} '{ident}' not found", status_code=404)


def _is_domain_name(host: str) -> bool:
    """A lowercase hostname of two or more labels, optionally behind a leftmost ``*.``.

    An all-numeric last label is refused, which is what keeps an IPv4 address
    out; an IPv6 address, a port, a scheme or a path fails the label grammar.
    """
    name = host[2:] if host.startswith("*.") else host
    labels = name.split(".")
    return (
        len(labels) >= 2
        and len(name) <= 253
        and not labels[-1].isdigit()
        and all(_HOST_LABEL.fullmatch(label) for label in labels)
    )


def normalize_mcp_server_url(url: str) -> str:
    """Match key for MCP server URLs: lowercase scheme+host, no trailing slash."""
    parts = urlsplit(str(url or "").strip())
    if not parts.scheme or not parts.netloc:
        raise _invalid(f"mcp_server_url must be an absolute URL, got {url!r}")
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, "")
    )


def _expired(expires_at: str | None) -> bool:
    """Whether an access token expiring at ``expires_at`` needs refreshing now.

    An unknown expiry never does: the token is used until the upstream refuses it.
    """
    if not expires_at:
        return False
    return parse_iso(expires_at) <= utcnow() + timedelta(seconds=_EXPIRY_SKEW_SECONDS)


class VaultService:
    """Vault + credential CRUD, and credential resolution for the proxies."""

    def __init__(
        self,
        *,
        vault_repo: VaultRepository | None = None,
        secret_store_name: str | None = None,
    ) -> None:
        self._repo = vault_repo or VaultRepository()
        self._secret_store_name = secret_store_name

    # The store is resolved per use (not captured at construction) so a
    # provider registered after service construction still wins by name.
    def _store(self) -> SecretStore:
        return secret_store_for_name(self._secret_store_name)

    @staticmethod
    def _scope(vault_id: str) -> str:
        return f"vault/{vault_id}"

    @staticmethod
    def _org_id(user: UserContext) -> str:
        return getattr(user, "org_id", None) or default_org_id()

    async def _secret_change(
        self,
        vault_id: str,
        *,
        put: Mapping[str, str] | None = None,
        remove: Sequence[str] = (),
        purge: bool = False,
    ) -> SecretStoreChange:
        """The secret-store writes that go with one metadata change of ``vault_id``.

        A store that keeps its values in the platform database writes them on
        the metadata transaction's connection, so values and metadata commit
        together or not at all. The values are sealed here, before that
        transaction opens, because sealing may call a key service.

        A store outside the database cannot join the transaction. Its writes run
        inside it after the metadata statements have succeeded and before the
        commit: a change the database refuses (a duplicate key, the credential
        limit, a Vault still in use) never reaches the store, and a store write
        that fails rolls the metadata back. Only a commit that fails after the
        store writes leaves the two apart; a create then discards its values
        (:meth:`SecretStoreChange.discard`), and an archive or delete can be repeated.
        """
        return await prepare_secret_change(
            self._store(), self._scope(vault_id), put=put, remove=remove, purge=purge
        )

    # ── vaults ──────────────────────────────────────────────────────────────

    async def create_vault(
        self,
        user: UserContext,
        *,
        display_name: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        name = str(display_name or "").strip()
        if not name:
            raise _invalid("display_name is required")
        if metadata is not None and not isinstance(metadata, dict):
            raise _invalid("metadata must be an object")
        doc = await self._repo.create_vault(
            {
                "org_id": self._org_id(user),
                "created_by": user.user_id,
                "display_name": name,
                "metadata": dict(metadata or {}),
            }
        )
        return self._vault_view(doc)

    async def list_vaults(self, user: UserContext) -> list[dict[str, Any]]:
        """The organization's newest Vaults, each with its active credentials."""
        vaults = await self._repo.list_vaults(org_id=self._org_id(user))
        credentials: dict[str, list[dict[str, Any]]] = {}
        for credential in await self._repo.list_credentials(
            [str(vault["vault_id"]) for vault in vaults], active_only=True
        ):
            credentials.setdefault(str(credential["vault_id"]), []).append(
                self._credential_view(credential)
            )
        return [
            {**self._vault_view(vault), "credentials": credentials.get(str(vault["vault_id"]), [])}
            for vault in vaults
        ]

    async def get_vault(self, user: UserContext, vault_id: str) -> dict[str, Any]:
        return self._vault_view(await self._must_access_vault(user, vault_id))

    async def archive_vault(
        self,
        user: UserContext,
        vault_id: str,
        *,
        ensure_unbound: Callable[[], Awaitable[None]],
    ) -> dict[str, Any]:
        """Purge every secret payload and archive the Vault and its credentials.

        The metadata stays, read-only, for audit. ``ensure_unbound`` refuses the
        archive by raising; it runs while the Vault's row is locked, inside the
        archive's transaction.
        """
        target = str(vault_id or "").strip()
        change = await self._secret_change(target, purge=True)
        vault = await self._repo.archive_vault(
            target,
            org_id=self._org_id(user),
            ensure_unbound=ensure_unbound,
            secrets=change.apply,
        )
        if vault is None:
            raise _not_found("vault", vault_id)
        return self._vault_view(vault)

    async def delete_vault(
        self,
        user: UserContext,
        vault_id: str,
        *,
        ensure_unbound: Callable[[], Awaitable[None]],
    ) -> None:
        """Hard delete: secrets, credentials, and the Vault row (no audit trail).

        ``ensure_unbound`` runs as in :meth:`archive_vault`. A binding it could
        not see still blocks the delete through its foreign key, which answers
        ``VAULT_IN_USE`` without naming the holder.
        """
        target = str(vault_id or "").strip()
        change = await self._secret_change(target, purge=True)
        try:
            deleted = await self._repo.delete_vault(
                target,
                org_id=self._org_id(user),
                ensure_unbound=ensure_unbound,
                secrets=change.apply,
            )
        except VaultInUse:
            raise APIError(
                code="VAULT_IN_USE",
                message=(
                    "Credential Vault is still assigned. Unbind it before deleting the Vault."
                ),
                status_code=409,
                data={"action": "delete", "holders": []},
            ) from None
        if not deleted:
            raise _not_found("vault", vault_id)

    # ── credentials ─────────────────────────────────────────────────────────

    async def create_credential(
        self,
        user: UserContext,
        vault_id: str,
        *,
        display_name: str | None = None,
        auth: dict[str, Any],
    ) -> dict[str, Any]:
        vault = await self._must_access_vault(user, vault_id)
        if vault.get("archived_at"):
            raise _invalid(f"vault '{vault_id}' is archived (read-only)")
        if not isinstance(auth, dict):
            raise _invalid("auth must be an object")
        auth_type = str(auth.get("type") or "").strip()
        if auth_type not in _ALL_AUTH_TYPES:
            raise _invalid(f"auth.type must be one of {list(_ALL_AUTH_TYPES)}")
        if auth_type in _EGRESS_AUTH_TYPES:
            # Capability-gate the API surface by how the credential is
            # delivered: header delivery needs a backend that declares it, and
            # everything else needs egress credential substitution. With no
            # such backend enabled, creating it could never lead to a working
            # session — fail at create with the reason, not later at attach.
            from astrabox.seams.sandbox import (
                any_enabled_backend_supports_egress_credential_injection,
                any_enabled_backend_supports_header_placeholder_credentials,
            )

            if (
                auth_type == AUTH_TYPE_ENVIRONMENT_VARIABLE
                and self._env_delivery(auth) == DELIVERY_HEADER
            ):
                if not any_enabled_backend_supports_header_placeholder_credentials():
                    raise APIError(
                        code="VAULT_ENV_CREDENTIAL_UNSUPPORTED",
                        message=(
                            "environment_variable credentials with delivery=header "
                            "need a sandbox backend that replaces the placeholder "
                            "inside one named request header "
                            "(SandboxProvider.supports_header_placeholder_credentials), "
                            "and no enabled backend supports it in this deployment. "
                            "Use delivery=substitution with an egress-capable sandbox "
                            "backend, or enable a backend that declares header delivery."
                        ),
                        status_code=400,
                    )
            elif not any_enabled_backend_supports_egress_credential_injection():
                raise APIError(
                    code="VAULT_ENV_CREDENTIAL_UNSUPPORTED",
                    message=(
                        "environment_variable/http_basic credentials need a sandbox backend "
                        "with egress credential substitution "
                        "(SandboxProvider.supports_egress_credential_injection), "
                        "and no enabled backend supports it in this deployment. "
                        "Use mcp_oauth/static_bearer/mcp_static_header credentials "
                        "with an egress-capable sandbox backend, or enable a "
                        "backend with an egress credential proxy."
                    ),
                    status_code=400,
                )

        meta_auth, secret_values = self._split_auth_payload(auth_type, auth)
        credential_id = new_credential_id()
        change = await self._secret_change(
            vault_id,
            put={f"{credential_id}/{field}": value for field, value in secret_values.items()},
        )
        try:
            credential = await self._repo.create_credential(
                {
                    "credential_id": credential_id,
                    "vault_id": vault_id,
                    "display_name": str(display_name or "").strip() or None,
                    "auth": meta_auth,
                },
                max_active=MAX_CREDENTIALS_PER_VAULT,
                secrets=change.apply,
            )
        except VaultNotFound:
            raise _not_found("vault", vault_id) from None
        except VaultArchived:
            raise _invalid(f"vault '{vault_id}' is archived (read-only)") from None
        except CredentialLimitReached:
            raise _invalid(
                f"vault '{vault_id}' already holds {MAX_CREDENTIALS_PER_VAULT} active "
                "credentials (the per-vault maximum)"
            ) from None
        except CredentialKeyTaken:
            raise self._key_taken(meta_auth) from None
        except BaseException:
            # The refusals above come before the secret values are written; any
            # other failure may come after, when the commit did not happen.
            await change.discard()
            raise
        return self._credential_view(credential)

    async def list_credentials(self, user: UserContext, vault_id: str) -> list[dict[str, Any]]:
        await self._must_access_vault(user, vault_id)
        return [
            self._credential_view(c) for c in await self._repo.list_credentials([vault_id])
        ]

    async def update_credential(
        self,
        user: UserContext,
        vault_id: str,
        credential_id: str,
        *,
        display_name: str | None = None,
        auth: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await self._must_access_vault(user, vault_id)
        credential = await self._must_get_credential(vault_id, credential_id)
        if credential.get("archived_at"):
            raise _invalid(f"credential '{credential_id}' is archived (read-only)")

        meta_auth = dict(credential.get("auth") or {})
        auth_type = str(meta_auth.get("type") or "")
        updates: dict[str, Any] = {}
        rotated: dict[str, str] = {}
        if display_name is not None:
            updates["display_name"] = str(display_name).strip() or None

        if auth is not None:
            if not isinstance(auth, dict):
                raise _invalid("auth must be an object")
            for immutable in (
                "type",
                "mcp_server_url",
                "header_name",
                "secret_name",
                "url",
                "username",
                "token_endpoint",
                "client_id",
            ):
                incoming = auth.get(immutable)
                if incoming is None:
                    continue
                current = meta_auth.get(immutable) or (meta_auth.get("refresh") or {}).get(immutable)
                if str(incoming) != str(current or ""):
                    raise _invalid(
                        f"auth.{immutable} is immutable after create — archive the "
                        "credential and create a new one to change it"
                    )
            if (
                auth_type == AUTH_TYPE_ENVIRONMENT_VARIABLE
                and auth.get("delivery") is not None
                and self._env_delivery(auth) != self._env_delivery(meta_auth)
            ):
                raise _invalid(
                    "auth.delivery is immutable after create — create a new "
                    "credential to deliver the secret another way"
                )
            # Rotate secret payloads (write-only fields).
            new_meta, secret_values = self._split_auth_payload(
                auth_type, {**meta_auth, **auth, "type": auth_type}, partial=True
            )
            # injection_location merges per-field; networking replaces whole.
            if "injection_location" in auth:
                merged = dict(meta_auth.get("injection_location") or {})
                merged.update(dict(auth.get("injection_location") or {}))
                new_meta["injection_location"] = self._validate_injection_location(merged)
            updates["auth"] = new_meta
            rotated = {
                f"{credential_id}/{field}": value for field, value in secret_values.items()
            }

        if not updates:
            return self._credential_view(credential)
        change = await self._secret_change(vault_id, put=rotated)
        updated = await self._repo.update_credential(
            credential_id, vault_id=vault_id, updates=updates, secrets=change.apply
        )
        if updated is None:
            # Archived or deleted since it was read: a deleted one answers 404 here.
            await self._must_get_credential(vault_id, credential_id)
            raise _invalid(f"credential '{credential_id}' is archived (read-only)")
        return self._credential_view(updated)

    async def archive_credential(
        self, user: UserContext, vault_id: str, credential_id: str
    ) -> dict[str, Any]:
        await self._must_access_vault(user, vault_id)
        credential = await self._must_get_credential(vault_id, credential_id)
        change = await self._secret_change(
            vault_id, remove=self._secret_keys(credential)
        )
        archived = await self._repo.archive_credential(
            credential_id, vault_id=vault_id, secrets=change.apply
        )
        if archived is None:
            raise _not_found("vault_credential", credential_id)
        return self._credential_view(archived)

    async def delete_credential(
        self, user: UserContext, vault_id: str, credential_id: str
    ) -> None:
        await self._must_access_vault(user, vault_id)
        credential = await self._must_get_credential(vault_id, credential_id)
        change = await self._secret_change(
            vault_id, remove=self._secret_keys(credential)
        )
        await self._repo.delete_credential(
            credential_id, vault_id=vault_id, secrets=change.apply
        )

    @staticmethod
    def _secret_keys(credential: dict[str, Any]) -> list[str]:
        """The secret-store keys a credential's type keeps its write-only fields under."""
        credential_id = str(credential["credential_id"])
        auth_type = str((credential.get("auth") or {}).get("type") or "")
        return [f"{credential_id}/{field}" for field in _SECRET_FIELDS.get(auth_type, ())]

    # ── session attach validation ───────────────────────────────────────────

    async def validate_binding_ids(
        self,
        user: UserContext,
        vault_ids: list[str],
        *,
        target_type: str,
    ) -> list[str]:
        """Validate an administrator's ordered binding for one managed target."""
        if target_type not in {"agent", "assistant"}:
            raise _invalid("target_type must be 'agent' or 'assistant'")
        cleaned = self._distinct_ids(vault_ids)
        vaults = {vault["vault_id"]: vault for vault in await self._repo.get_vaults(cleaned)}
        org_id = self._org_id(user)
        for vault_id in cleaned:
            vault = vaults.get(vault_id)
            if vault is None or vault["org_id"] != org_id:
                raise _not_found("vault", vault_id)
            if vault["archived_at"]:
                raise _invalid(f"vault '{vault_id}' is archived and cannot be bound")
        return cleaned

    async def describe_binding(
        self, user: UserContext, vault_ids: list[str]
    ) -> list[dict[str, Any]]:
        """Return ordered, secret-free Vault summaries for the admin console."""
        ids = [str(vault_id or "").strip() for vault_id in vault_ids]
        vaults = {vault["vault_id"]: vault for vault in await self._repo.get_vaults(ids)}
        org_id = self._org_id(user)
        for vault_id in ids:
            vault = vaults.get(vault_id)
            if vault is None or vault["org_id"] != org_id:
                raise _not_found("vault", vault_id)
        credentials: dict[str, list[dict[str, Any]]] = {}
        for credential in await self._repo.list_credentials(ids):
            credentials.setdefault(str(credential["vault_id"]), []).append(
                self._credential_view(credential)
            )
        return [
            {**self._vault_view(vaults[vault_id]), "credentials": credentials.get(vault_id, [])}
            for vault_id in ids
        ]

    async def validate_bound_vaults_for_session(
        self,
        vault_ids: list[str],
        *,
        backend_name: str,
        backend_supports_egress_injection: bool,
        backend_supports_header_credentials: bool,
    ) -> list[str]:
        """Validate current managed bindings when a Session is created.

        Authorization was checked when an administrator saved the binding. This
        runtime check does not consult the conversation user's identity; it only
        verifies that each Vault still exists, remains active, and that the
        selected sandbox backend can deliver every active outbound credential
        the way it is configured. A header-delivery ``environment_variable``
        credential needs ``backend_supports_header_credentials`` alone; every
        other outbound credential needs ``ASTRABOX_SANDBOX_CREDENTIAL_VAULT``
        and ``backend_supports_egress_injection``.
        """
        from astrabox.common.utils.settings import load_astrabox_settings

        vault_enabled = bool(
            getattr(
                load_astrabox_settings(),
                "sandbox_credential_vault_enabled",
                False,
            )
        )
        cleaned = self._distinct_ids(vault_ids)
        if not cleaned:
            return
        fetched_vaults, creds = await asyncio.gather(
            self._repo.get_vaults(cleaned),
            self._repo.list_credentials(
                cleaned, active_only=True, auth_types=_EGRESS_AUTH_TYPES
            ),
        )
        vaults = {vault["vault_id"]: vault for vault in fetched_vaults}
        outbound: dict[str, list[dict[str, Any]]] = {}
        for item in creds:
            outbound.setdefault(str(item["vault_id"]), []).append(item)
        for vault_id in cleaned:
            vault = vaults.get(vault_id)
            if vault is None or vault["archived_at"]:
                raise _invalid(
                    f"managed credential vault '{vault_id}' is missing or archived"
                )
            for credential in outbound.get(vault_id, []):
                self._require_session_delivery(
                    vault_id,
                    credential,
                    backend_name=backend_name,
                    vault_enabled=vault_enabled,
                    backend_supports_egress_injection=backend_supports_egress_injection,
                    backend_supports_header_credentials=backend_supports_header_credentials,
                )
        return cleaned

    def _require_session_delivery(
        self,
        vault_id: str,
        credential: dict[str, Any],
        *,
        backend_name: str,
        vault_enabled: bool,
        backend_supports_egress_injection: bool,
        backend_supports_header_credentials: bool,
    ) -> None:
        """Refuse one outbound credential the Session's backend cannot deliver."""
        auth = dict(credential.get("auth") or {})
        if (
            auth.get("type") == AUTH_TYPE_ENVIRONMENT_VARIABLE
            and self._env_delivery(auth) == DELIVERY_HEADER
        ):
            if not backend_supports_header_credentials:
                raise APIError(
                    code="VAULT_ENV_CREDENTIAL_UNSUPPORTED",
                    message=(
                        f"managed credential vault '{vault_id}' contains a "
                        "header-delivery environment_variable credential, but "
                        f"sandbox backend '{backend_name}' cannot replace a "
                        "placeholder inside a named request header."
                    ),
                    status_code=400,
                )
            return
        if not vault_enabled:
            raise APIError(
                code="VAULT_ENV_CREDENTIAL_UNSUPPORTED",
                message=(
                    f"managed credential vault '{vault_id}' contains an "
                    "outbound credential, which requires protected "
                    "delivery. Set ASTRABOX_SANDBOX_CREDENTIAL_VAULT=1 or "
                    "remove that credential from the managed binding."
                ),
                status_code=400,
            )
        if not backend_supports_egress_injection:
            raise APIError(
                code="VAULT_ENV_CREDENTIAL_UNSUPPORTED",
                message=(
                    f"managed credential vault '{vault_id}' contains "
                    f"outbound credential of type '{auth.get('type')}', but "
                    f"sandbox backend '{backend_name}' cannot keep its real "
                    "value outside the sandbox."
                ),
                status_code=400,
            )

    @staticmethod
    def _distinct_ids(vault_ids: Sequence[Any]) -> list[str]:
        """``vault_ids`` stripped, without blanks or repeats, in first-seen order."""
        stripped = (str(raw or "").strip() for raw in vault_ids)
        return list(dict.fromkeys(vault_id for vault_id in stripped if vault_id))

    # ── egress-side resolution ──────────────────────────────────────────────


    async def resolve_mcp_credentials(
        self,
        vault_ids: list[str],
        server_urls: list[str],
    ) -> list[MCPOutboundCredential]:
        """Resolve the first-vault match for each requested MCP destination.

        This is the egress-side shape used by direct sandbox MCP clients. It
        preserves the credential id and normalized lookup URL so an engine can
        map a provider's upstream credential onto the gateway URL it actually
        dials without putting either the header or its value in engine config.
        Resolution is intentionally fresh: static rotations and OAuth refresh
        are picked up when the runtime prepares the next turn.
        """

        targets: list[str] = []
        for server_url in server_urls:
            try:
                target = normalize_mcp_server_url(server_url)
            except APIError:
                continue
            if target not in targets:
                targets.append(target)

        matches = {
            str(credential["auth"]["mcp_server_url"]): credential
            for credential in await self._repo.find_mcp_credentials(
                self._distinct_ids(vault_ids or []), targets
            )
        }
        ordered_creds = [matches[t] for t in targets if t in matches]
        if not ordered_creds:
            return []
        store_requests: list[tuple[str, str]] = []
        static_keys: dict[str, tuple[tuple[str, str], str, str]] = {}
        oauth_refresh_creds: list[dict[str, Any]] = []
        for cred in ordered_creds:
            cid = str(cred["credential_id"])
            vault_id = str(cred["vault_id"])
            auth = dict(cred.get("auth") or {})
            auth_type = auth.get("type")
            scope = self._scope(vault_id)
            if auth_type == AUTH_TYPE_STATIC_BEARER:
                req = (scope, f"{cid}/token")
                store_requests.append(req)
                static_keys[cid] = (req, "Authorization", "Bearer ")
            elif auth_type == AUTH_TYPE_MCP_STATIC_HEADER:
                req = (scope, f"{cid}/value")
                store_requests.append(req)
                static_keys[cid] = (req, str(auth["header_name"]), "")
            elif not _expired(auth.get("expires_at")):
                req = (scope, f"{cid}/access_token")
                store_requests.append(req)
                static_keys[cid] = (req, "Authorization", "Bearer ")
            else:
                oauth_refresh_creds.append(cred)

        secrets_coro = (
            _fetch_store_secrets(self._store(), store_requests)
            if store_requests
            else asyncio.sleep(0, result={})
        )
        refreshed_coro = (
            asyncio.gather(
                *(self._headers_for(str(c["vault_id"]), c) for c in oauth_refresh_creds)
            )
            if oauth_refresh_creds
            else asyncio.sleep(0, result=[])
        )
        fetched_secrets, refreshed_headers = await asyncio.gather(secrets_coro, refreshed_coro)
        refreshed_by_cid = {
            str(c["credential_id"]): hdr
            for c, hdr in zip(oauth_refresh_creds, refreshed_headers, strict=True)
        }
        resolved: list[MCPOutboundCredential] = []
        for target in targets:
            credential = matches.get(target)
            if credential is None:
                continue
            cid = str(credential["credential_id"])
            if cid in refreshed_by_cid:
                headers = refreshed_by_cid[cid]
            else:
                req, header_name, prefix = static_keys[cid]
                secret_val = fetched_secrets.get(req)
                if not secret_val:
                    raise APIError(
                        code="VAULT_CREDENTIAL_UNAVAILABLE",
                        message=(
                            f"vault credential '{cid}' has no "
                            f"{'token' if req[1].endswith('/token') else 'value' if req[1].endswith('/value') else 'access token'} payload"
                        ),
                        status_code=502,
                    )
                headers = {header_name: f"{prefix}{secret_val}"}
            resolved.append(
                MCPOutboundCredential(
                    credential_id=cid,
                    target_url=target,
                    headers=headers,
                )
            )
        return resolved

    async def resolve_env_credentials(
        self,
        vault_ids: list[str],
        *,
        placeholder_context: str | None = None,
    ) -> list[EgressCredential]:
        """Every ``environment_variable`` credential these vaults carry.

        The egress-side view: the real value, plus an opaque placeholder. With
        a private per-sandbox ``placeholder_context``, repeated resolution for
        that live box returns the same placeholder (the runner and a later
        terminal therefore address the same Vault entry). A new sandbox
        generation changes the placeholder, so one recovered from an old
        transcript or stale box matches nothing in the replacement box. Calls
        without a context preserve the fresh-per-call behavior.

        Each credential carries its ``delivery`` — a record saved without one
        is ``substitution`` — and, for header delivery, its ``header_name``.

        Two secrets claiming one ``secret_name`` raise instead of one silently
        winning: the box has a single environment, and a credential that lost a
        race it could not see would authenticate as the wrong identity.
        """
        resolved: list[EgressCredential] = []
        claimed: dict[str, str] = {}
        credentials = await self._repo.list_credentials(
            self._distinct_ids(vault_ids or []),
            active_only=True,
            auth_types=(AUTH_TYPE_ENVIRONMENT_VARIABLE,),
        )
        static_requests: list[tuple[str, str]] = []
        for credential in credentials:
            auth = dict(credential.get("auth") or {})
            credential_id = str(credential["credential_id"])
            secret_name = str(auth.get("secret_name") or "").strip()
            if secret_name in claimed:
                raise APIError(
                    code="VAULT_CREDENTIAL_CONFLICT",
                    message=(
                        f"credentials {claimed[secret_name]!r} and {credential_id!r} "
                        f"both claim environment variable {secret_name!r}; the sandbox "
                        "has one environment, so detach one of the vaults"
                    ),
                    status_code=409,
                )
            claimed[secret_name] = credential_id
            if not auth.get("oauth"):
                static_requests.append((self._scope(str(credential["vault_id"])), f"{credential_id}/secret_value"))

        oauth_creds = [c for c in credentials if (c.get("auth") or {}).get("oauth")]
        static_secrets_coro = _fetch_store_secrets(self._store(), static_requests)
        oauth_coros = [
            self._granted_access_token(str(c["vault_id"]), c) for c in oauth_creds
        ]
        if oauth_coros:
            static_secrets, oauth_list = await asyncio.gather(
                static_secrets_coro,
                asyncio.gather(*oauth_coros),
            )
            oauth_results = {
                str(c["credential_id"]): res for c, res in zip(oauth_creds, oauth_list, strict=True)
            }
        else:
            static_secrets = await static_secrets_coro
            oauth_results = {}

        for credential in credentials:
            vault_id = str(credential["vault_id"])
            auth = dict(credential.get("auth") or {})
            credential_id = str(credential["credential_id"])
            secret_name = str(auth.get("secret_name") or "").strip()
            expires_at: str | None = None
            if auth.get("oauth"):
                secret_value, expires_at = oauth_results[credential_id]
            else:
                secret_value = static_secrets.get((self._scope(vault_id), f"{credential_id}/secret_value"))
            if not secret_value:
                raise APIError(
                    code="VAULT_CREDENTIAL_UNAVAILABLE",
                    message=(
                        f"vault credential {credential_id!r} has no secret_value payload"
                    ),
                    status_code=502,
                )
            resolved.append(
                EgressCredential(
                    credential_id=credential_id,
                    secret_name=secret_name,
                    secret_value=secret_value,
                    placeholder=mint_placeholder(
                        credential_id,
                        context=placeholder_context,
                    ),
                    networking=dict(auth.get("networking") or {}),
                    injection_location=dict(auth.get("injection_location") or {}),
                    allow_insecure_http=bool(auth.get("allow_insecure_http", False)),
                    allowed_requests=dict(auth.get("allowed_requests") or {}),
                    delivery=self._env_delivery(auth),
                    header_name=str(auth.get("header_name") or ""),
                    expires_at=expires_at,
                )
            )
        return resolved

    async def list_env_credential_contracts(
        self, vault_ids: list[str]
    ) -> list[dict[str, Any]]:
        """Return non-secret environment credential contracts without unsealing secrets."""
        ids = self._distinct_ids(vault_ids or [])
        if not ids:
            return []
        list_contracts = getattr(self._repo, "list_env_credential_contracts", None)
        if callable(list_contracts):
            raw_items = await list_contracts(ids)
        else:
            raw_items = [
                {
                    "credential_id": cred["credential_id"],
                    "vault_id": cred["vault_id"],
                    "secret_name": (cred.get("auth") or {}).get("secret_name"),
                    "delivery": (cred.get("auth") or {}).get("delivery"),
                    "header_name": (cred.get("auth") or {}).get("header_name"),
                    "networking": dict((cred.get("auth") or {}).get("networking") or {}),
                    "injection_location": dict(
                        (cred.get("auth") or {}).get("injection_location") or {}
                    ),
                    "allow_insecure_http": bool(
                        (cred.get("auth") or {}).get("allow_insecure_http", False)
                    ),
                    "allowed_requests": dict(
                        (cred.get("auth") or {}).get("allowed_requests") or {}
                    ),
                }
                for cred in await self._repo.list_credentials(
                    ids,
                    active_only=True,
                    auth_types=(AUTH_TYPE_ENVIRONMENT_VARIABLE,),
                )
            ]
        contracts: list[dict[str, Any]] = []
        claimed: dict[str, str] = {}
        for item in raw_items:
            credential_id = str(item["credential_id"])
            secret_name = str(item.get("secret_name") or "").strip()
            if secret_name in claimed:
                raise APIError(
                    code="VAULT_CREDENTIAL_CONFLICT",
                    message=(
                        f"credentials {claimed[secret_name]!r} and {credential_id!r} "
                        f"both claim environment variable {secret_name!r}; the sandbox "
                        "has one environment, so detach one of the vaults"
                    ),
                    status_code=409,
                )
            claimed[secret_name] = credential_id
            contracts.append(
                {
                    "credential_id": credential_id,
                    "secret_name": secret_name,
                    "delivery": self._env_delivery(item),
                    "header_name": str(item.get("header_name") or ""),
                    "networking": dict(item.get("networking") or {}),
                    "injection_location": dict(item.get("injection_location") or {}),
                    "allow_insecure_http": bool(item.get("allow_insecure_http", False)),
                    "allowed_requests": dict(item.get("allowed_requests") or {}),
                }
            )
        return contracts

    async def resolve_http_basic_credentials(
        self, vault_ids: list[str]
    ) -> list[HTTPBasicEgressCredential]:
        """Resolve HTTPS authentication without putting secrets in the workload.

        The first bound Vault with an exact destination wins, as for MCP.
        Overlapping destination paths remain subject to the provider's matching
        rules; the platform never guesses a credential from a repository URL.
        """
        selected: list[tuple[str, str, dict[str, Any]]] = []
        seen_urls: set[str] = set()
        for credential in await self._repo.list_credentials(
            self._distinct_ids(vault_ids), active_only=True, auth_types=(AUTH_TYPE_HTTP_BASIC,)
        ):
            auth = credential.get("auth") or {}
            url = str(auth["url"])
            if url in seen_urls:
                continue
            seen_urls.add(url)
            selected.append((url, str(credential["credential_id"]), credential))

        secrets_map = await _fetch_store_secrets(
            self._store(),
            [
                (self._scope(str(cred["vault_id"])), f"{cred_id}/password")
                for _url, cred_id, cred in selected
            ],
        )
        resolved: list[HTTPBasicEgressCredential] = []
        for url, credential_id, credential in selected:
            auth = credential.get("auth") or {}
            password = secrets_map.get(
                (self._scope(str(credential["vault_id"])), f"{credential_id}/password")
            )
            if not password:
                raise APIError(
                    code="VAULT_CREDENTIAL_UNAVAILABLE",
                    message=f"vault credential {credential_id!r} has no password payload",
                    status_code=502,
                )
            resolved.append(
                HTTPBasicEgressCredential(
                    credential_id=credential_id,
                    url=url,
                    username=str(auth["username"]),
                    password=password,
                )
            )
        return resolved

    async def resolve_egress_credentials(
        self, vault_ids: list[str], *, placeholder_context: str | None = None
    ) -> list[EgressCredential | HTTPBasicEgressCredentialSet]:
        """Resolve the same assigned outbound credentials for cold and warm boxes."""
        from astrabox.core.service.orchestrator.runtime.mcp_credentials import mcp_vault_scope_id

        env_creds, basic_creds = await asyncio.gather(
            self.resolve_env_credentials(vault_ids, placeholder_context=placeholder_context),
            self.resolve_http_basic_credentials(vault_ids),
        )
        return [
            *env_creds,
            HTTPBasicEgressCredentialSet(
                scope_id=mcp_vault_scope_id(vault_ids),
                credentials=tuple(basic_creds),
            ),
        ]

    async def _headers_for(
        self, vault_id: str, credential: dict[str, Any]
    ) -> dict[str, str]:
        credential_id = str(credential["credential_id"])
        auth = dict(credential.get("auth") or {})
        scope = self._scope(vault_id)

        if auth.get("type") == AUTH_TYPE_STATIC_BEARER:
            token = await self._store().get(scope=scope, key=f"{credential_id}/token")
            if not token:
                raise APIError(
                    code="VAULT_CREDENTIAL_UNAVAILABLE",
                    message=f"vault credential '{credential_id}' has no token payload",
                    status_code=502,
                )
            return {"Authorization": f"Bearer {token}"}

        if auth.get("type") == AUTH_TYPE_MCP_STATIC_HEADER:
            value = await self._store().get(
                scope=scope, key=f"{credential_id}/value"
            )
            if not value:
                raise APIError(
                    code="VAULT_CREDENTIAL_UNAVAILABLE",
                    message=f"vault credential '{credential_id}' has no value payload",
                    status_code=502,
                )
            return {str(auth["header_name"]): value}

        # mcp_oauth: an expired access token is refreshed before use.
        token: str | None = None
        if _expired(auth.get("expires_at")):
            refreshed = await self._refresh_once(vault_id, credential)
            if refreshed is not None:
                token = refreshed[0]
        if not token:
            token = await self._store().get(scope=scope, key=f"{credential_id}/access_token")
        if not token:
            raise APIError(
                code="VAULT_CREDENTIAL_UNAVAILABLE",
                message=f"vault credential '{credential_id}' has no access token payload",
                status_code=502,
            )
        return {"Authorization": f"Bearer {token}"}

    async def _granted_access_token(
        self, vault_id: str, credential: dict[str, Any]
    ) -> tuple[str, str]:
        """The access token an ``environment_variable`` credential's grant gives, and its expiry.

        The token is obtained on first use and again once it is inside the
        renewal window, under the same claim as an ``mcp_oauth`` refresh, so
        every replica and conversation using the credential shares one token.
        """
        credential_id = str(credential["credential_id"])
        expires_at = (credential.get("auth") or {}).get("expires_at")
        token: str | None = None
        if not expires_at or _expired(expires_at):
            refreshed = await self._refresh_once(vault_id, credential)
            if refreshed is not None and refreshed[0] and refreshed[1]:
                return refreshed[0], str(refreshed[1])
            current = await self._repo.get_credential(credential_id)
            expires_at = ((current or {}).get("auth") or {}).get("expires_at")
        if not token:
            token = await self._store().get(
                scope=self._scope(vault_id), key=f"{credential_id}/access_token"
            )
        if not token or not expires_at:
            raise APIError(
                code="VAULT_CREDENTIAL_UNAVAILABLE",
                message=f"vault credential '{credential_id}' has no access token",
                status_code=502,
            )
        return token, str(expires_at)

    async def _refresh_once(
        self, vault_id: str, credential: dict[str, Any]
    ) -> tuple[str, str | None] | None:
        """Renew an access token that needs it, once across every replica.

        A provider may rotate the refresh token on each use and revoke the whole
        grant when a used one comes back, so two replicas must never refresh the
        same token. The refresh runs only under a claim taken by compare-and-set
        on the credential row
        (:meth:`~astrabox.persistence.repository.vault_repository.VaultRepository.claim_oauth_refresh`):
        it succeeds only while the row still carries the expiry this caller
        judged expired and no live claim exists. A caller that does not get the
        claim waits for the holder's result, re-reading the row until its expiry
        moves; if the holder gives the claim up without a result, the waiting
        caller takes it and tries in turn. Waiting ends with an error after
        :data:`_REFRESH_CLAIM_S`.
        """
        credential_id = str(credential["credential_id"])
        auth = dict(credential.get("auth") or {})
        endpoint = auth.get("refresh") or auth.get("oauth") or {}
        if not str(endpoint.get("token_endpoint") or "").strip():
            raise APIError(
                code="VAULT_CREDENTIAL_EXPIRED",
                message=(
                    f"vault credential '{credential_id}' access token is expired and no "
                    "refresh configuration is set — rotate the credential"
                ),
                status_code=502,
            )
        # ``None`` for a granted token not yet obtained.
        observed = auth.get("expires_at")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _REFRESH_CLAIM_S
        while True:
            claimed = await self._repo.claim_oauth_refresh(
                credential_id, expires_at=observed, lease_s=_REFRESH_CLAIM_S
            )
            if claimed is not None:
                return await self._refresh_claimed(vault_id, claimed)
            current = await self._repo.get_credential(credential_id)
            if current is None or current["archived_at"]:
                raise APIError(
                    code="VAULT_CREDENTIAL_UNAVAILABLE",
                    message=(
                        f"vault credential '{credential_id}' was archived or deleted while "
                        "its access token was being refreshed"
                    ),
                    status_code=502,
                )
            if current["auth"].get("expires_at") != observed:
                return None
            if loop.time() >= deadline:
                raise APIError(
                    code="VAULT_CREDENTIAL_REFRESH_FAILED",
                    message=(
                        f"vault credential '{credential_id}' is being refreshed by another "
                        f"request that did not finish within {_REFRESH_CLAIM_S:.0f}s"
                    ),
                    status_code=502,
                )
            await asyncio.sleep(_REFRESH_POLL_S)

    async def _refresh_claimed(
        self, vault_id: str, credential: dict[str, Any]
    ) -> tuple[str, str | None]:
        """Refresh under the claim ``credential`` carries, and record the result.

        The new tokens and the new expiry commit together, and committing
        releases the claim. A failure gives the claim up so the next caller can
        try at once instead of after the claim lapses.
        """
        credential_id = str(credential["credential_id"])
        claim = str(credential["refresh_claimed_until"])
        try:
            if (credential.get("auth") or {}).get("oauth"):
                access_token, expires_at = await self._exchange_grant(vault_id, credential)
                rotated_refresh = ""
            else:
                access_token, rotated_refresh, expires_at = await self._exchange_refresh_token(
                    vault_id, credential
                )
            put = {f"{credential_id}/access_token": access_token}
            if rotated_refresh:
                put[f"{credential_id}/refresh_token"] = rotated_refresh
            change = await self._secret_change(vault_id, put=put)
            refreshed = await self._repo.complete_oauth_refresh(
                credential_id, claim=claim, expires_at=expires_at, secrets=change.apply
            )
        except BaseException:
            try:
                await self._repo.release_oauth_refresh(credential_id, claim=claim)
            except Exception:
                logger.warning(
                    "vault credential refresh claim not released; it lapses after %.0fs: "
                    "credential=%s",
                    _REFRESH_CLAIM_S,
                    credential_id,
                    exc_info=True,
                )
            raise
        if refreshed is None:
            raise APIError(
                code="VAULT_CREDENTIAL_UNAVAILABLE",
                message=(
                    f"vault credential '{credential_id}' was archived or deleted while "
                    "its access token was being refreshed"
                ),
                status_code=502,
            )
        logger.info(
            "vault credential refreshed: credential=%s expires_at=%s", credential_id, expires_at
        )
        return access_token, expires_at

    async def _exchange_refresh_token(
        self, vault_id: str, credential: dict[str, Any]
    ) -> tuple[str, str, str | None]:
        """Exchange the stored refresh token at the token endpoint.

        Returns the new access token, the rotated refresh token (empty when the
        endpoint keeps the old one) and the new expiry, if the endpoint gave one.
        """
        credential_id = str(credential["credential_id"])
        refresh = dict((credential.get("auth") or {}).get("refresh") or {})
        refresh_token = await self._store().get(
            scope=self._scope(vault_id), key=f"{credential_id}/refresh_token"
        )
        if not refresh_token:
            raise APIError(
                code="VAULT_CREDENTIAL_EXPIRED",
                message=f"vault credential '{credential_id}' is expired and has no refresh token",
                status_code=502,
            )

        payload, expires_at = await self._token_request(
            vault_id,
            credential_id,
            refresh,
            {"grant_type": "refresh_token", "refresh_token": refresh_token},
        )
        return payload["access_token"], str(payload.get("refresh_token") or "").strip(), expires_at

    async def _exchange_grant(
        self, vault_id: str, credential: dict[str, Any]
    ) -> tuple[str, str]:
        """Run an ``environment_variable`` credential's grant; the access token and its expiry.

        The grant is run again for every renewal. A refresh token the endpoint
        returns is not kept: it would be a second, rotating secret to keep in
        step across replicas for a token the stored grant already obtains.
        """
        credential_id = str(credential["credential_id"])
        oauth = dict((credential.get("auth") or {}).get("oauth") or {})
        data = {"grant_type": str(oauth["grant_type"])}
        if oauth["grant_type"] == "password":
            password = await self._store().get(
                scope=self._scope(vault_id), key=f"{credential_id}/password"
            )
            if not password:
                raise APIError(
                    code="VAULT_CREDENTIAL_UNAVAILABLE",
                    message=f"vault credential '{credential_id}' has no password payload",
                    status_code=502,
                )
            data["username"] = str(oauth["username"])
            data["password"] = password
        payload, expires_at = await self._token_request(vault_id, credential_id, oauth, data)
        if expires_at is None:
            raise APIError(
                code="VAULT_CREDENTIAL_REFRESH_FAILED",
                message=(
                    f"vault credential '{credential_id}' token endpoint returned no expires_in, "
                    "so the token cannot be renewed before it expires"
                ),
                status_code=502,
            )
        return payload["access_token"], expires_at

    async def _token_request(
        self,
        vault_id: str,
        credential_id: str,
        endpoint: Mapping[str, Any],
        data: dict[str, str],
    ) -> tuple[dict[str, Any], str | None]:
        """Post ``data`` to a credential's token endpoint as its client.

        Returns the response, which carries a non-empty ``access_token``, and
        the expiry its ``expires_in`` gives, if any.
        """
        token_endpoint = str(endpoint.get("token_endpoint") or "").strip()
        scope_key = self._scope(vault_id)
        auth_method = str(endpoint.get("auth_method") or "none").strip()
        client_id = str(endpoint.get("client_id") or "").strip()
        if str(endpoint.get("scope") or "").strip():
            data["scope"] = str(endpoint["scope"]).strip()
        request_auth = None
        if auth_method == "client_secret_basic":
            client_secret = await self._store().get(
                scope=scope_key, key=f"{credential_id}/client_secret"
            )
            request_auth = (client_id, client_secret or "")
        elif auth_method == "client_secret_post":
            client_secret = await self._store().get(
                scope=scope_key, key=f"{credential_id}/client_secret"
            )
            data["client_id"] = client_id
            data["client_secret"] = client_secret or ""
        else:  # public client
            data["client_id"] = client_id

        try:
            async with asyncio.timeout(_REFRESH_TIMEOUT_S):
                response = await _refresh_http_client().post(token_endpoint, data=data, auth=request_auth)
        except Exception as exc:
            raise APIError(
                code="VAULT_CREDENTIAL_REFRESH_FAILED",
                message=f"vault credential '{credential_id}' refresh request failed: {exc}",
                status_code=502,
            ) from exc
        if response.status_code >= 400:
            raise APIError(
                code="VAULT_CREDENTIAL_REFRESH_FAILED",
                message=(
                    f"vault credential '{credential_id}' refresh rejected by token endpoint "
                    f"(status={response.status_code}): {response.text[:300]}"
                ),
                status_code=502,
            )
        payload = response.json()
        access_token = str(payload.get("access_token") or "").strip() if isinstance(payload, dict) else ""
        if not access_token:
            raise APIError(
                code="VAULT_CREDENTIAL_REFRESH_FAILED",
                message=f"vault credential '{credential_id}' refresh returned no access_token",
                status_code=502,
            )
        expires_in = payload.get("expires_in")
        expires_at = None
        if isinstance(expires_in, (int, float)) and expires_in > 0:
            expires_at = (utcnow() + timedelta(seconds=int(expires_in))).isoformat()
        return {**payload, "access_token": access_token}, expires_at

    # ── payload shaping / validation ────────────────────────────────────────

    def _split_auth_payload(
        self, auth_type: str, auth: dict[str, Any], *, partial: bool = False
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Split an auth payload into (metadata doc, write-only secret values).

        ``partial`` (update path) lets secret fields be absent — absent means
        "keep the stored payload"; present means rotate.
        """
        secrets: dict[str, str] = {}

        def _take_secret(field: str, *, required: bool) -> None:
            value = auth.get(field)
            if value is None or str(value) == "":
                if required and not partial:
                    raise _invalid(f"auth.{field} is required for type={auth_type}")
                return
            secrets[field] = str(value)

        if auth_type == AUTH_TYPE_HTTP_BASIC:
            raw_url = str(auth.get("url") or "").strip()
            try:
                url = urlsplit(raw_url)
                port = url.port
            except ValueError as exc:
                raise _invalid("auth.url is not a valid HTTPS destination") from exc
            path = url.path.rstrip("/")
            if (
                url.scheme != "https" or not url.hostname or port not in (None, 443)
                or url.username is not None or url.password is not None
                or url.query or url.fragment or not path or path == "/"
                or any(c in raw_url for c in ("*", "?", "[", "]", "%", "\\", "\r", "\n", "\t", " "))
                or any(part in (".", "..", "") for part in path.lstrip("/").split("/"))
            ):
                raise _invalid("auth.url must be a clean HTTPS destination with a non-root path")
            username = str(auth.get("username") or "").strip()
            if not username or any(c in username for c in (":", "\r", "\n", "\x00")):
                raise _invalid("auth.username must be non-empty and contain no colon or control characters")
            _take_secret("password", required=True)
            return {
                "type": auth_type,
                "url": urlunsplit(("https", url.hostname.lower(), path, "", "")),
                "username": username,
            }, secrets

        if auth_type == AUTH_TYPE_STATIC_BEARER:
            meta = {
                "type": auth_type,
                "mcp_server_url": normalize_mcp_server_url(str(auth.get("mcp_server_url") or "")),
            }
            _take_secret("token", required=True)
            return meta, secrets

        if auth_type == AUTH_TYPE_MCP_STATIC_HEADER:
            header_name = str(auth.get("header_name") or "").strip()
            if not _HTTP_HEADER_NAME.fullmatch(header_name):
                raise _invalid(
                    "auth.header_name must be a valid HTTP request header name"
                )
            if header_name.lower() in _FORBIDDEN_STATIC_HEADERS:
                raise _invalid(
                    f"auth.header_name {header_name!r} is reserved; use the typed "
                    "OAuth or bearer credential for Authorization, and do not "
                    "override HTTP routing headers"
                )
            meta = {
                "type": auth_type,
                "mcp_server_url": normalize_mcp_server_url(
                    str(auth.get("mcp_server_url") or "")
                ),
                "header_name": header_name,
            }
            _take_secret("value", required=True)
            return meta, secrets

        if auth_type == AUTH_TYPE_MCP_OAUTH:
            meta = {
                "type": auth_type,
                "mcp_server_url": normalize_mcp_server_url(str(auth.get("mcp_server_url") or "")),
                "expires_at": self._validate_expires_at(auth.get("expires_at")),
            }
            _take_secret("access_token", required=True)
            refresh_in = auth.get("refresh")
            if refresh_in is not None:
                if not isinstance(refresh_in, dict):
                    raise _invalid("auth.refresh must be an object")
                auth_method = str(refresh_in.get("auth_method") or "none").strip()
                if auth_method not in _REFRESH_AUTH_METHODS:
                    raise _invalid(f"auth.refresh.auth_method must be one of {list(_REFRESH_AUTH_METHODS)}")
                token_endpoint = str(refresh_in.get("token_endpoint") or "").strip()
                if not token_endpoint:
                    raise _invalid("auth.refresh.token_endpoint is required when refresh is set")
                meta["refresh"] = {
                    "token_endpoint": token_endpoint,
                    "client_id": str(refresh_in.get("client_id") or "").strip(),
                    "auth_method": auth_method,
                    "scope": str(refresh_in.get("scope") or "").strip() or None,
                }
                refresh_token = refresh_in.get("refresh_token")
                if refresh_token:
                    secrets["refresh_token"] = str(refresh_token)
                elif not partial:
                    raise _invalid("auth.refresh.refresh_token is required when refresh is set")
                client_secret = refresh_in.get("client_secret")
                if client_secret:
                    secrets["client_secret"] = str(client_secret)
                elif auth_method in ("client_secret_basic", "client_secret_post") and not partial:
                    raise _invalid(f"auth.refresh.client_secret is required for {auth_method}")
            return meta, secrets

        # environment_variable
        secret_name = str(auth.get("secret_name") or "").strip()
        if not secret_name:
            raise _invalid("auth.secret_name is required for type=environment_variable")
        networking = auth.get("networking")
        if networking is None:
            raise _invalid(
                "auth.networking is required for type=environment_variable "
                '(use {"type": "limited", "allowed_hosts": [...]} — recommended — '
                'or {"type": "unrestricted"})'
            )
        delivery = self._env_delivery(auth)
        if delivery == DELIVERY_HEADER:
            refused = [name for name in _SUBSTITUTION_ONLY_FIELDS if name in auth]
            if refused:
                raise _invalid(
                    ", ".join(f"auth.{name}" for name in refused)
                    + " cannot be set with delivery=header: header delivery "
                    "replaces the placeholder only inside auth.header_name and "
                    "has no body, method, path or cleartext rule"
                )
            header_name = str(auth.get("header_name") or "").strip()
            if not _HTTP_HEADER_NAME.fullmatch(header_name):
                raise _invalid(
                    "auth.header_name must be a valid HTTP request header name "
                    "for delivery=header"
                )
            meta = {
                "type": auth_type,
                "secret_name": secret_name,
                "delivery": delivery,
                "header_name": header_name,
                "networking": self._validate_header_networking(networking),
            }
            self._take_environment_value(auth, meta, secrets, partial=partial)
            return meta, secrets
        if str(auth.get("header_name") or "").strip():
            raise _invalid("auth.header_name applies only to delivery=header")
        meta = {
            "type": auth_type,
            "secret_name": secret_name,
            "delivery": delivery,
            "networking": self._validate_networking(networking),
            "injection_location": self._validate_injection_location(
                auth.get("injection_location") or {"header": True, "body": True}
            ),
        }
        if "allowed_requests" in auth:
            allowed_requests = auth.get("allowed_requests")
            if allowed_requests is None and partial:
                # PATCH uses null as an explicit request to remove the optional
                # method/path limit. An empty object is rejected because it
                # looks configured while matching everything.
                pass
            else:
                meta["allowed_requests"] = self._validate_allowed_requests(
                    allowed_requests
                )
        if "allow_insecure_http" in auth:
            allow_insecure_http = auth.get("allow_insecure_http")
            if not isinstance(allow_insecure_http, bool):
                raise _invalid("auth.allow_insecure_http must be a boolean")
            meta["allow_insecure_http"] = allow_insecure_http
        self._take_environment_value(auth, meta, secrets, partial=partial)
        return meta, secrets

    @staticmethod
    def _take_environment_value(
        auth: Mapping[str, Any], meta: dict[str, Any], secrets: dict[str, str], *, partial: bool
    ) -> None:
        """An ``environment_variable`` credential's value: stored, or obtained by a grant.

        ``auth.oauth`` names an OAuth2 token endpoint and a grant. The platform
        then obtains the access token there and renews it before it expires;
        that token is the value the egress boundary substitutes. Saving the
        grant forgets the token obtained under the previous configuration.
        """
        oauth = auth.get("oauth")
        value = auth.get("secret_value")
        if oauth is None:
            if value is None or str(value) == "":
                if not partial:
                    raise _invalid("auth.secret_value is required for type=environment_variable")
                return
            secrets["secret_value"] = str(value)
            return
        if value is not None and str(value) != "":
            raise _invalid(
                "auth.secret_value and auth.oauth are alternatives: a credential's value is "
                "stored or obtained by a grant. Create a new credential to change which"
            )
        if not isinstance(oauth, dict):
            raise _invalid("auth.oauth must be an object")
        grant_type = str(oauth.get("grant_type") or "").strip()
        if grant_type not in _TOKEN_GRANT_TYPES:
            raise _invalid(f"auth.oauth.grant_type must be one of {list(_TOKEN_GRANT_TYPES)}")
        auth_method = str(oauth.get("auth_method") or "none").strip()
        if auth_method not in _REFRESH_AUTH_METHODS:
            raise _invalid(f"auth.oauth.auth_method must be one of {list(_REFRESH_AUTH_METHODS)}")
        token_endpoint = str(oauth.get("token_endpoint") or "").strip()
        endpoint = urlsplit(token_endpoint)
        if endpoint.scheme not in ("https", "http") or not endpoint.hostname or endpoint.fragment:
            raise _invalid("auth.oauth.token_endpoint must be an http(s) URL")
        client_id = str(oauth.get("client_id") or "").strip()
        if not client_id:
            raise _invalid("auth.oauth.client_id is required")
        confidential = auth_method in ("client_secret_basic", "client_secret_post")
        if grant_type == "client_credentials" and not confidential:
            raise _invalid(
                "auth.oauth.auth_method must be client_secret_basic or client_secret_post "
                "for grant_type=client_credentials: the client's secret is the credential"
            )
        username = str(oauth.get("username") or "").strip()
        if grant_type == "password" and not username:
            raise _invalid("auth.oauth.username is required for grant_type=password")
        if grant_type != "password" and (username or oauth.get("password")):
            raise _invalid("auth.oauth.username and password apply only to grant_type=password")
        meta["oauth"] = {
            "token_endpoint": token_endpoint,
            "client_id": client_id,
            "auth_method": auth_method,
            "scope": str(oauth.get("scope") or "").strip() or None,
            "grant_type": grant_type,
            "username": username or None,
        }
        meta["expires_at"] = None
        for field, required in (
            ("password", grant_type == "password"),
            ("client_secret", confidential),
        ):
            given = oauth.get(field)
            if given is not None and str(given) != "":
                secrets[field] = str(given)
            elif required and not partial:
                raise _invalid(f"auth.oauth.{field} is required")

    @staticmethod
    def _validate_networking(networking: Any) -> dict[str, Any]:
        if not isinstance(networking, dict):
            raise _invalid("auth.networking must be an object")
        kind = str(networking.get("type") or "").strip()
        if kind == "unrestricted":
            return {"type": "unrestricted"}
        if kind == "limited":
            hosts = networking.get("allowed_hosts")
            if not isinstance(hosts, list) or not hosts or any(not str(h).strip() for h in hosts):
                raise _invalid("auth.networking.allowed_hosts must be a non-empty list of hosts")
            return {"type": "limited", "allowed_hosts": [str(h).strip().lower() for h in hosts]}
        raise _invalid('auth.networking.type must be "limited" or "unrestricted"')

    @staticmethod
    def _env_delivery(auth: Mapping[str, Any]) -> str:
        """The ``delivery`` an ``environment_variable`` document names; absent is substitution."""
        raw = auth.get("delivery")
        if raw is None:
            return DELIVERY_SUBSTITUTION
        delivery = str(raw).strip()
        if delivery not in _ENV_DELIVERIES:
            raise _invalid(f"auth.delivery must be one of {list(_ENV_DELIVERIES)}")
        return delivery

    @staticmethod
    def _validate_header_networking(networking: Any) -> dict[str, Any]:
        """``limited`` networking whose every entry is a domain name, for header delivery.

        A header-delivery backend matches hosts by name only. A port, scheme or
        IP address in an entry would read as a restriction that nothing applies,
        so each is refused rather than stripped.
        """
        if (
            not isinstance(networking, dict)
            or str(networking.get("type") or "").strip() != "limited"
        ):
            raise _invalid(
                'auth.networking must be {"type": "limited", "allowed_hosts": [...]} '
                "for delivery=header"
            )
        hosts = networking.get("allowed_hosts")
        if not isinstance(hosts, list) or not hosts:
            raise _invalid("auth.networking.allowed_hosts must be a non-empty list of hosts")
        cleaned: list[str] = []
        for raw in hosts:
            host = str(raw or "").strip().lower()
            if not _is_domain_name(host):
                raise _invalid(
                    f"auth.networking.allowed_hosts entry {raw!r} is not a domain "
                    "name: delivery=header accepts a fully qualified hostname, "
                    "optionally with a leftmost *. wildcard, and no scheme, port, "
                    "path or IP address"
                )
            if host not in cleaned:
                cleaned.append(host)
        return {"type": "limited", "allowed_hosts": cleaned}

    @staticmethod
    def _validate_injection_location(location: Any) -> dict[str, bool]:
        if not isinstance(location, dict):
            raise _invalid("auth.injection_location must be an object")
        header = bool(location.get("header", False))
        body = bool(location.get("body", False))
        if not header and not body:
            raise _invalid("auth.injection_location must enable header and/or body")
        return {"header": header, "body": body}

    @staticmethod
    def _validate_allowed_requests(value: Any) -> dict[str, list[str]]:
        """Validate optional HTTP method/path limits without silently widening them."""
        if not isinstance(value, dict):
            raise _invalid("auth.allowed_requests must be an object")
        unknown = sorted(set(value) - {"methods", "paths"})
        if unknown:
            raise _invalid(
                "auth.allowed_requests contains unknown fields: " + ", ".join(unknown)
            )

        result: dict[str, list[str]] = {}
        if "methods" in value:
            raw_methods = value.get("methods")
            if (
                not isinstance(raw_methods, list)
                or not raw_methods
                or len(raw_methods) > _MAX_REQUEST_MATCH_VALUES
            ):
                raise _invalid(
                    "auth.allowed_requests.methods must be a non-empty list with at "
                    f"most {_MAX_REQUEST_MATCH_VALUES} HTTP methods"
                )
            methods: list[str] = []
            for raw in raw_methods:
                method = str(raw or "").strip().upper()
                if not _HTTP_METHOD.fullmatch(method):
                    raise _invalid(
                        "auth.allowed_requests.methods contains an invalid HTTP method"
                    )
                if method not in methods:
                    methods.append(method)
            result["methods"] = methods

        if "paths" in value:
            raw_paths = value.get("paths")
            if (
                not isinstance(raw_paths, list)
                or not raw_paths
                or len(raw_paths) > _MAX_REQUEST_MATCH_VALUES
            ):
                raise _invalid(
                    "auth.allowed_requests.paths must be a non-empty list with at "
                    f"most {_MAX_REQUEST_MATCH_VALUES} absolute path patterns"
                )
            paths: list[str] = []
            for raw in raw_paths:
                path = str(raw or "").strip()
                if (
                    not path.startswith("/")
                    or "?" in path
                    or "#" in path
                    or any(char.isspace() for char in path)
                ):
                    raise _invalid(
                        "auth.allowed_requests.paths must contain absolute request "
                        "path patterns without a query, fragment, or whitespace"
                    )
                if path not in paths:
                    paths.append(path)
            result["paths"] = paths

        if not result:
            raise _invalid(
                "auth.allowed_requests must contain methods, paths, or both; omit "
                "the field when no HTTP request limit is needed"
            )
        return result

    @staticmethod
    def _validate_expires_at(value: Any) -> str | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            return parse_iso(raw).isoformat()
        except ValueError as exc:
            raise _invalid("auth.expires_at must be an ISO-8601 time") from exc

    @staticmethod
    def _key_taken(meta_auth: dict[str, Any]) -> APIError:
        """The 409 for a second active credential with ``meta_auth``'s key in one Vault."""
        auth_type = str(meta_auth.get("type") or "")
        if auth_type in _MCP_AUTH_TYPES:
            key_field = "mcp_server_url"
        elif auth_type == AUTH_TYPE_HTTP_BASIC:
            key_field = "url"
        else:
            key_field = "secret_name"
        key = str(meta_auth.get(key_field) or "")
        return APIError(
            code="VAULT_CREDENTIAL_CONFLICT",
            message=(
                f"vault already holds an active credential for {key_field}="
                f"{key!r}; {key_field} is unique per vault (archive the "
                "existing credential to replace it)"
            ),
            status_code=409,
        )

    # ── views / guards ──────────────────────────────────────────────────────

    async def _must_access_vault(self, user: UserContext, vault_id: str) -> dict[str, Any]:
        vault = await self._repo.get_vault(str(vault_id or "").strip())
        if not vault or str(vault.get("org_id") or "") != self._org_id(user):
            raise _not_found("vault", vault_id)
        return vault

    async def _must_get_credential(self, vault_id: str, credential_id: str) -> dict[str, Any]:
        credential = await self._repo.get_credential(str(credential_id or "").strip())
        if not credential or str(credential.get("vault_id") or "") != vault_id:
            raise _not_found("vault_credential", credential_id)
        return credential

    @staticmethod
    def _vault_view(doc: dict[str, Any]) -> dict[str, Any]:
        return {
            "vault_id": doc.get("vault_id"),
            "display_name": doc.get("display_name"),
            "metadata": dict(doc.get("metadata") or {}),
            "archived_at": doc.get("archived_at"),
            "created_at": doc.get("created_at"),
            "updated_at": doc.get("updated_at"),
        }

    @staticmethod
    def _credential_view(doc: dict[str, Any]) -> dict[str, Any]:
        """Public credential shape — key fields + rules, NEVER secret payloads."""
        auth = dict(doc.get("auth") or {})
        view_auth: dict[str, Any] = {"type": auth.get("type")}
        for field in (
            "mcp_server_url",
            "header_name",
            "secret_name",
            "delivery",
            "url",
            "username",
            "expires_at",
            "networking",
            "injection_location",
            "allowed_requests",
            "allow_insecure_http",
        ):
            if auth.get(field) is not None:
                view_auth[field] = auth[field]
        refresh = auth.get("refresh")
        if isinstance(refresh, dict):
            view_auth["refresh"] = {
                key: refresh.get(key)
                for key in ("token_endpoint", "client_id", "auth_method", "scope")
                if refresh.get(key) is not None
            }
        oauth = auth.get("oauth")
        if isinstance(oauth, dict):
            # The expiry is the last token's, renewed on use: not a date the
            # credential stops working on.
            view_auth.pop("expires_at", None)
            view_auth["oauth"] = {
                key: oauth.get(key)
                for key in ("token_endpoint", "client_id", "auth_method", "scope", "grant_type", "username")
                if oauth.get(key) is not None
            }
        return {
            "credential_id": doc.get("credential_id"),
            "vault_id": doc.get("vault_id"),
            "display_name": doc.get("display_name"),
            "auth": view_auth,
            "archived_at": doc.get("archived_at"),
            "created_at": doc.get("created_at"),
            "updated_at": doc.get("updated_at"),
        }
