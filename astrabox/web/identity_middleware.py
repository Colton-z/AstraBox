"""Per-request web identity binding — the wire between the identity seam and
every ``get_current_user_context`` reader.

A pure-ASGI middleware (NOT ``BaseHTTPMiddleware``, whose task hop can drop
ContextVars set in ``dispatch``): it runs the configured
:class:`~astrabox.seams.identity.WebIdentityResolver` once per HTTP/WS request
and, when it returns a :class:`UserContext`, binds it via
``set_current_user_context`` for the duration of the request — so the
handler call sites that read ``get_current_user_context`` observe the
authenticated identity with no change to any of them.

The built-in resolver asserts the deployment's one local administrator. An
authenticated resolver instead asserts the verified external identity and maps
its configured administrator group onto AstraBox's fixed internal role.
"""

from __future__ import annotations

import os
import re
from typing import Any

from starlette.routing import get_route_path

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import (
    API_ADMIN_SCOPE,
    API_READ_SCOPE,
    API_WRITE_SCOPE,
    PLATFORM_ADMIN_ROLE,
    reset_current_user_context,
    set_current_user_context,
)

logger = get_logger(__name__)


#: Path prefixes a strict SSO resolver's rejection is downgraded on — machine /
#: capability surfaces that carry their OWN auth and must never be broken by
#: front-door identity. Each line states why it is self-authorizing:
_DEFAULT_EXEMPT_PREFIXES: tuple[str, ...] = (
    # Satori resolves the same identity seam itself: WS credentials arrive in IDENTIFY.
    "/api/satori/",
    # Public share links: the capability is the signed link itself (no login).
    "/api/v1/share/",
    "/api/v1/artifact-share/",
    # Deployment triggers authenticate via their own credential (HMAC /
    # scheduler secret / channel provider auth); only trigger endpoints may
    # live under this prefix — admin CRUD stays under /api/v1/admin/**.
    "/api/v1/deployments/",
    # Only the signed or token-authenticated receiver lives here. Management
    # stays under the ordinary Agent routes, including rotation and revocation.
    "/api/v1/prewarm-webhooks/",
    # Sandbox->host callbacks are authorized by a per-sandbox capability token.
    "/api/v1/sandbox-callback/",
    # Sandbox->backend transcript writes carry a per-session capability token in
    # the path (/api/v1/sbxcap/{token}/...); the route verifies it. The
    # un-scoped /api/v1/transcript/ path is deliberately NOT exempt — it is
    # fail-closed unless the capability requirement is opted out.
    "/api/v1/sbxcap/",
    # Sandbox MCP URLs carry an HMAC over deployment id and server name. The
    # platform-mcp route verifies that path capability before resolving a binding.
    "/api/v1/platform-mcp/",
    # AgentGateway extAuthz verifies an optional gateway shared secret plus a
    # domain-separated HMAC capability token scoped to one Session and MCP server.
    "/api/v1/mcp-gateway/",
    # Assistant A2A verifies a workspace-and-target-bound bearer and resolves
    # the current owner from persisted records before entering the Agent service.
    "/api/v1/assistant-a2a/",
    # The built-in OIDC login flow IS the door: login/callback carry their own
    # protection (signed state+PKCE flow cookie, ID-token verification) and a
    # strict resolver 401 here would lock the user out of signing in.
    "/api/v1/auth/",
)


_EXEMPT_PREFIXES_CACHE: dict[str, tuple[str, ...]] = {}


def _exempt_prefixes() -> tuple[str, ...]:
    """Auth-exempt path prefixes; ``ASTRABOX_AUTH_EXEMPT_PREFIXES`` REPLACES them.

    When the (comma-separated) env override is set it supplants the default
    prefix list wholesale. The exact rules in :func:`_is_exempt_path` that do
    not depend on this list (``/healthz`` and public static paths) always hold.
    """
    override = str(os.getenv("ASTRABOX_AUTH_EXEMPT_PREFIXES", "") or "").strip()
    cached = _EXEMPT_PREFIXES_CACHE.get(override)
    if cached is not None:
        return cached
    prefixes = (
        tuple(part.strip() for part in override.split(",") if part.strip())
        if override
        else _DEFAULT_EXEMPT_PREFIXES
    )
    if len(_EXEMPT_PREFIXES_CACHE) >= 32:
        _EXEMPT_PREFIXES_CACHE.clear()
    _EXEMPT_PREFIXES_CACHE[override] = prefixes
    return prefixes


def _is_exempt_path(path: str) -> bool:
    """Whether a strict resolver's rejection is downgraded to "proceed anonymous".

    Two invariants hold even when the prefix list is overridden:

    * exact ``/healthz`` — the liveness probe is unauthenticated by design;
    * any path NOT under ``/api/`` — the SPA's static assets are public; every
      privileged surface lives behind ``/api/``.
    Plus any configured/default machine-capability prefix (see
    :data:`_DEFAULT_EXEMPT_PREFIXES`).
    """
    if path == "/healthz":
        return True
    if not path.startswith("/api/"):
        return True
    return any(path.startswith(prefix) for prefix in _exempt_prefixes())


def _is_admin_path(path: str) -> bool:
    """Admin console surface. The single ``/api/v1/admin`` prefix (deliberately no
    trailing slash) covers both ``/api/v1/admin/*`` and ``/api/v1/admin-api/*``."""
    return path.startswith("/api/v1/admin")


def _is_session_management_path(scope: dict[str, Any], path: str) -> bool:
    """Session operations whose service checks the caller's resource ACL."""
    prefix = "/api/v1/admin/sessions/"
    if not path.startswith(prefix):
        return False
    parts = path.removeprefix(prefix).split("/")
    method = str(scope.get("method") or "GET").upper()
    if method == "GET":
        return parts in (["all"], ["transcripts"]) or (
            len(parts) == 2
            and bool(parts[0])
            and parts[1] in {"detail", "trace", "transcript"}
        )
    return method == "POST" and len(parts) == 2 and bool(parts[0]) and parts[1] == "kill"


def _is_deployment_management_path(scope: dict[str, Any], path: str) -> bool:
    """Trigger operations whose service checks the target Agent's ACL."""
    method = str(scope.get("method") or "GET").upper()
    if path == "/api/v1/admin/deployments":
        return method == "GET"
    prefix = "/api/v1/admin/agents/"
    if not path.startswith(prefix):
        return False
    parts = path.removeprefix(prefix).split("/")
    if len(parts) < 2 or not all(parts) or parts[1] != "deployments":
        return False
    if len(parts) == 2:
        return method in {"GET", "POST"}
    if len(parts) == 3:
        return method in {"PUT", "DELETE"}
    if len(parts) == 4 and parts[3] == "runs":
        return method in {"GET", "POST"}
    return len(parts) == 6 and parts[3] == "runs" and parts[5] == "replay" and method == "POST"


def _required_api_scope(scope: dict[str, Any], path: str) -> str | None:
    """Return the OAuth scope a machine identity needs for this route."""

    if not path.startswith("/api/") or _is_exempt_path(path):
        return None
    if _is_admin_path(path):
        return API_ADMIN_SCOPE
    if scope.get("type") == "websocket":
        return API_WRITE_SCOPE
    method = str(scope.get("method") or "GET").upper()
    if method == "OPTIONS":
        return None
    if method == "POST" and re.fullmatch(r"/api/v1/agents/[^/]+/a2a", path):
        # All A2A JSON-RPC methods use POST. The A2A service checks the
        # method-specific read/write scope after the SDK decodes the envelope.
        return None
    if method == "POST" and re.fullmatch(r"/api/v1/agents/[^/]+/a2a/tasks/[^/]+:subscribe", path):
        return API_READ_SCOPE
    if method in {"GET", "HEAD"}:
        return API_READ_SCOPE
    return API_WRITE_SCOPE


def _headers_from_scope(scope: dict[str, Any]) -> dict[str, str]:
    """Lower-cased header mapping from an ASGI scope (last value wins).

    Reads ``scope['headers']`` only — never touches the receive channel, so the
    request body stays intact for the downstream app.
    """
    headers: dict[str, str] = {}
    for raw_key, raw_value in scope.get("headers") or []:
        try:
            key = bytes(raw_key).decode("latin-1").lower()
            value = bytes(raw_value).decode("latin-1")
        except Exception:
            continue
        headers[key] = value
    return headers


class WebIdentityMiddleware:
    """ASGI middleware that binds the resolved web identity per request."""

    def __init__(
        self,
        app: Any,
        resolver: Any,
        capability_bearer_paths: dict[str, tuple[str, ...]] | None = None,
        api_key_service: Any | None = None,
        api_key_prefix: str | None = None,
    ) -> None:
        self._app = app
        self._resolver = resolver
        #: Deployment-issued capability credentials the front door must not
        #: judge: for the named route path, a bearer carrying one of these
        #: prefixes skips the resolver and reaches the route UNSTAMPED — the
        #: route's own verifier accepts or refuses it (fail-closed; see the
        #: Agent MCP facade's `_caller`). Scoped to (path, prefix) pairs so
        #: the same bearer on any other path still meets the front door.
        self._capability_bearer_paths = dict(capability_bearer_paths or {})
        self._api_key_service = api_key_service
        self._api_key_prefix = str(api_key_prefix or "")

    def _is_capability_bearer(self, path: str, headers: dict[str, str]) -> bool:
        prefixes = self._capability_bearer_paths.get(path)
        if not prefixes:
            return False
        presented = str(headers.get("authorization") or "").strip()
        if not presented.lower().startswith("bearer "):
            return False
        secret = presented[7:].strip()
        return secret.startswith(prefixes)

    def _extract_api_key_bearer(self, headers: dict[str, str]) -> str | None:
        if self._api_key_service is None or not self._api_key_prefix:
            return None
        presented = str(headers.get("authorization") or "").strip()
        if not presented.lower().startswith("bearer "):
            return None
        secret = presented[7:].strip()
        if secret.startswith(self._api_key_prefix):
            return secret
        return None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return

        headers = _headers_from_scope(scope)
        # Classify by the ROUTE path (root_path stripped), exactly as the
        # router sees it. Under a root_path deployment (ASGI sub-mount,
        # `uvicorn --root-path`, a prefixing reverse proxy) the raw
        # scope["path"] carries the mount prefix, every `/api/` prefix check
        # missed, and the whole API surface silently ran anonymous — the
        # failure mode of raw-path classification is auth-off, not an error.
        path = get_route_path(scope) or "/"
        if self._is_capability_bearer(path, headers):
            await self._app(scope, receive, send)
            return
        try:
            api_key = self._extract_api_key_bearer(headers)
            if api_key is not None and self._api_key_service is not None:
                user = await self._api_key_service.resolve(api_key)
            else:
                user = await self._resolver.resolve(headers)
        except APIError as exc:
            # A strict resolver rejected (missing/invalid credential). Exempt
            # machine/capability paths must NOT be broken by front-door SSO — they
            # carry their own auth, so they proceed unauthenticated. Every other
            # path is rejected with the mapped HTTP error.
            if not _is_exempt_path(path):
                await self._reject(scope, receive, send, exc)
                return
            user = None

        required_scope = _required_api_scope(scope, path)
        if (
            user is not None
            and user.api_scopes is not None
            and required_scope is not None
            and required_scope not in user.api_scopes
        ):
            await self._reject(
                scope,
                receive,
                send,
                APIError(
                    code="API_TOKEN_SCOPE_INSUFFICIENT",
                    message=f"API token requires scope {required_scope}",
                    status_code=403,
                    data={"required_scope": required_scope},
                ),
            )
            return

        from astrabox.core.service.environment_access import (
            environment_access_scope,
            require_environment_access,
        )

        with environment_access_scope():
            if (
                path.startswith("/api/") and not _is_exempt_path(path)
                and path not in {"/api/v1/user/current", "/api/v1/environments"}
            ):
                try:
                    await require_environment_access(
                        user, operation=str(scope.get("method") or "websocket") + " " + path,
                    )
                except APIError as exc:
                    await self._reject(scope, receive, send, exc)
                    return

            # Admin-surface gate. With the no-auth DEFAULT resolver (single-user,
            # host-is-yours) the console stays open. The moment a real resolver is
            # configured, the admin surface hard-gates: anonymous never passes
            # (a strict resolver that returns None instead of raising must not
            # silently reopen the console), and an asserted identity needs the
            # admin role. Session and trigger management check the target's ACL in
            # their services; unscoped operations and account delegation stay gated.
            if (
                (user is None or user.is_guest)
                and _is_admin_path(path)
                and not getattr(self._resolver, "is_no_auth_default", False)
            ):
                await self._reject(
                    scope,
                    receive,
                    send,
                    APIError(
                        code="ADMIN_IDENTITY_REQUIRED",
                        message="admin surface requires an authenticated identity",
                        status_code=401,
                    ),
                )
                return
            if (
                user is not None
                and _is_admin_path(path)
                and PLATFORM_ADMIN_ROLE not in user.roles
                and not _is_session_management_path(scope, path)
                and not _is_deployment_management_path(scope, path)
            ):
                await self._reject(
                    scope,
                    receive,
                    send,
                    APIError(
                        code="ADMIN_ROLE_REQUIRED",
                        message="admin role required",
                        status_code=403,
                    ),
                )
                return

            token = set_current_user_context(user) if user is not None else None
            try:
                await self._app(scope, receive, send)
            finally:
                if token is not None:
                    reset_current_user_context(token)

    @staticmethod
    async def _reject(scope: dict[str, Any], receive: Any, send: Any, exc: APIError) -> None:
        """Map any rejecting ``APIError`` to the response, honouring its status.

        Serves both the auth reject (401) and the admin-role gate (403): the HTTP
        status comes from ``exc.status_code`` (401 only as a last-resort default),
        and a websocket is closed with policy-violation 1008 in either case.
        """
        if scope.get("type") == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        import json

        from astrabox.common.utils.api_response import error_response

        # The standard platform envelope, exactly as route errors emit it —
        # including the exception's safe ``data`` payload (secret-free by the
        # APIError contract). A cookie/SSO resolver raising with
        # ``data.login_url`` needs that payload on the wire so the frontend
        # can drive a login redirect instead of a dead error screen.
        body = json.dumps(error_response(exc)).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
        ]
        if int(getattr(exc, "status_code", 401) or 401) == 401 and (
            get_route_path(scope) or "/"
        ) == "/api/v1/mcp":
            headers.append(
                (b"www-authenticate", b'Bearer realm="astrabox-mcp"')
            )
        await send(
            {
                "type": "http.response.start",
                "status": int(getattr(exc, "status_code", 401) or 401),
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})
