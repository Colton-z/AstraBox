"""The built-in OIDC login flow (``/api/v1/auth/*``).

Registered only when ``ASTRABOX_WEB_IDENTITY=oidc`` — these routes are the
door itself, so the identity middleware exempts the prefix and each endpoint
carries its own protection: ``state`` + PKCE ride a short-lived signed flow
cookie, and the callback verifies the IdP's ID token (signature via JWKS,
audience, issuer) before minting the session cookie the
:class:`~astrabox.providers.identity_oidc.OidcSessionWebIdentityResolver`
authenticates every subsequent request with.

No password and no IdP access token is ever stored: the session cookie carries
only identity claims (sub/email/name/roles and the checked Casdoor
organization) under the deployment's own signing key.
"""

from __future__ import annotations

import asyncio
import hmac
import os
import re
import secrets
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from jwt import PyJWKClient

_DEFAULT_PYJWK_CLIENT = PyJWKClient
_JWKS_CLIENTS: dict[str, PyJWKClient] = {}


def _jwks_client_for_uri(jwks_uri: str) -> PyJWKClient:
    if PyJWKClient is not _DEFAULT_PYJWK_CLIENT:
        return PyJWKClient(jwks_uri)
    client = _JWKS_CLIENTS.get(jwks_uri)
    if client is None:
        client = PyJWKClient(jwks_uri)
        _JWKS_CLIENTS[jwks_uri] = client
    return client

from astrabox.api.documentation import object_schema, query_parameter
from astrabox.common.http_pool import managed_async_client
from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.deploy.public_path import public_path, public_path_prefix, public_url
from astrabox.identity.oidc import OidcIdentityRejected, require_casdoor_organization
from astrabox.providers.identity_oidc import (
    FLOW_COOKIE,
    SESSION_COOKIE,
    OidcProviderConfig,
    discover,
    make_pkce_pair,
    mint_flow_token,
    mint_session_token,
    roles_from_claims,
    verify_flow_token,
    verify_session_token,
)

logger = get_logger(__name__)

_registered_on: int | None = None

_LOGIN_PATH = "/api/v1/auth/login"
_CALLBACK_PATH = "/api/v1/auth/callback"
# The flow cookie is sent only to the login and callback routes.
_FLOW_COOKIE_PATH = "/api/v1/auth/"
# What a browser resolves as a "." or ".." path segment, percent-encoded or not
# (the WHATWG URL standard's single-dot and double-dot segments).
_DOT_SEGMENTS = frozenset({".", "%2e", "..", ".%2e", "%2e.", "%2e%2e"})


def _safe_next(raw: str | None) -> str:
    """Return ``raw`` only when it is a console route, else ``/``.

    ``next`` is a path inside the console; the callback puts the public path
    prefix in front of it. Anything else would let the post-login redirect
    leave the console: an absolute URL or a protocol-relative ``//host`` path
    leaves the site, and a ``.`` or ``..`` segment is resolved by the browser
    out of the prefix, into another application on the same host.
    """
    value = str(raw or "").strip()
    path = value.split("?", 1)[0].split("#", 1)[0]
    segments = {segment.lower() for segment in path.split("/")}
    if value.startswith("/") and not value.startswith("//") and not segments & _DOT_SEGMENTS:
        return value
    return "/"


_SESSION_LINK_KEYS = (
    ("account", "ASTRABOX_ACCOUNT_URL"),
    ("billing", "ASTRABOX_BILLING_URL"),
    ("support", "ASTRABOX_SUPPORT_URL"),
)


def _safe_session_link(raw: object) -> str | None:
    """Return ``raw`` only when it is a safe same-origin relative path."""
    if not isinstance(raw, str):
        return None
    if any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in raw):
        return None
    value = raw.strip()
    if not value.startswith("/") or value.startswith("//"):
        return None
    if ":" in value or "\\" in value:
        return None
    return value


def _resolve_session_links(app: FastAPI) -> dict[str, str]:
    configured = getattr(app.state, "auth_session_links", None)
    configured_map = configured if isinstance(configured, Mapping) else {}
    links: dict[str, str] = {}
    for key, env_name in _SESSION_LINK_KEYS:
        raw = configured_map[key] if key in configured_map else os.environ.get(env_name)
        safe = _safe_session_link(raw)
        if safe is not None:
            links[key] = safe
    return links


_SETTINGS_SECTION_ID_RE = re.compile(r"^[a-z0-9-]+$")
_SETTINGS_SECTION_ICONS = frozenset(
    {"user", "credit-card", "bar-chart", "life-buoy", "shield", "settings"}
)


def _safe_extension_label(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    if any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in raw):
        return None
    value = raw.strip()
    return value or None


def _resolve_settings_extension(app: FastAPI) -> dict[str, Any] | None:
    """Return a sanitized ``settings_extension`` descriptor from ``app.state``."""
    raw = getattr(app.state, "settings_extension", None)
    if not isinstance(raw, Mapping):
        return None
    script_url = _safe_session_link(raw.get("script_url"))
    if script_url is None:
        return None
    raw_css = raw.get("css_url")
    css_url = _safe_session_link(raw_css) if raw_css is not None else None
    raw_sections = raw.get("sections")
    if not isinstance(raw_sections, (list, tuple)):
        return None
    sections: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in raw_sections:
        if not isinstance(entry, Mapping):
            continue
        section_id = entry.get("id")
        if (
            not isinstance(section_id, str)
            or not _SETTINGS_SECTION_ID_RE.fullmatch(section_id)
            or section_id in seen_ids
        ):
            continue
        label = _safe_extension_label(entry.get("label"))
        if label is None:
            continue
        icon = entry.get("icon")
        if not isinstance(icon, str) or icon not in _SETTINGS_SECTION_ICONS:
            continue
        section: dict[str, Any] = {
            "id": section_id,
            "label": label,
            "icon": icon,
        }
        label_zh = _safe_extension_label(entry.get("label_zh"))
        if label_zh is not None:
            section["label_zh"] = label_zh
        raw_order = entry.get("order")
        if isinstance(raw_order, int) and not isinstance(raw_order, bool):
            section["order"] = raw_order
        seen_ids.add(section_id)
        sections.append(section)
    if not sections:
        return None
    result: dict[str, Any] = {
        "script_url": script_url,
        "sections": sections,
    }
    if css_url is not None:
        result["css_url"] = css_url
    return result


def _redirect_uri(request: Request, config: OidcProviderConfig) -> str:
    if config.redirect_url_override:
        return config.redirect_url_override
    return public_url(request, _CALLBACK_PATH)


def _require_callback_at_public_path(config: OidcProviderConfig) -> None:
    """Refuse an ``ASTRABOX_OIDC_REDIRECT_URL`` the callback route cannot receive.

    The identity provider returns the browser to this URL, and the route
    answers it below the public path prefix. An override whose path is anything
    else, such as one written before the deployment was published under a
    prefix, would send every sign-in to an address that leads nowhere.
    """

    if not config.redirect_url_override:
        return
    expected = public_path(_CALLBACK_PATH)
    if urlsplit(config.redirect_url_override).path.rstrip("/") != expected:
        raise RuntimeError(
            f"ASTRABOX_OIDC_REDIRECT_URL must name {expected}, where AstraBox receives "
            "the sign-in callback below ASTRABOX_PUBLIC_PATH_PREFIX="
            f"{public_path_prefix() or '(empty)'}; got {config.redirect_url_override}"
        )


def _cookie_secure(request: Request, config: OidcProviderConfig) -> bool:
    if config.redirect_url_override:
        return urlsplit(config.redirect_url_override).scheme == "https"
    return request.url.scheme == "https"


def _auth_error(status: int, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"success": False, "code": "AUTH_FLOW_FAILED", "message": message},
    )


def _identity_rejected(exc: OidcIdentityRejected) -> JSONResponse:
    logger.warning("oidc login refused: %s", exc)
    error = APIError(
        code="IDENTITY_ORGANIZATION_REJECTED",
        message=f"sign-in refused: {exc}",
        status_code=403,
    )
    return JSONResponse(status_code=403, content=error.to_response_payload())


def register_auth_routes(app: FastAPI) -> None:
    global _registered_on
    if _registered_on == id(app):
        return
    _registered_on = id(app)

    # Config is resolved once, at registration — same fail-loud posture as the
    # resolver: a deployment that selects oidc but misconfigures it breaks at
    # boot, not at first login.
    config = OidcProviderConfig.load()
    _require_callback_at_public_path(config)

    @app.get(
        _LOGIN_PATH,
        status_code=302,
        response_class=RedirectResponse,
        openapi_extra={
            "x-configuration": "ASTRABOX_WEB_IDENTITY=oidc",
            "parameters": [
                query_parameter(
                    "next",
                    "string",
                    "Console path to visit after login; external URLs are refused.",
                    default="/",
                )
            ],
        },
        responses={
            302: {
                "description": "Redirect to the IdP; sets the signed astrabox_auth_flow PKCE/state cookie.",
                "headers": {
                    "Location": {"schema": {"type": "string"}},
                    "Set-Cookie": {"schema": {"type": "string"}},
                },
            }
        },
    )
    async def auth_login(request: Request) -> Response:
        document = await discover(config)
        state = secrets.token_urlsafe(24)
        code_verifier, code_challenge = make_pkce_pair()
        next_url = _safe_next(request.query_params.get("next"))
        params = {
            "response_type": "code",
            "client_id": config.client_id,
            "redirect_uri": _redirect_uri(request, config),
            "scope": config.scopes,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        url = str(document["authorization_endpoint"]) + "?" + urlencode(params)
        response = RedirectResponse(url, status_code=302)
        response.set_cookie(
            FLOW_COOKIE,
            mint_flow_token(state=state, code_verifier=code_verifier, next_url=next_url),
            max_age=600,
            httponly=True,
            samesite="lax",
            secure=_cookie_secure(request, config),
            path=public_path(_FLOW_COOKIE_PATH),
        )
        return response

    @app.get(
        _CALLBACK_PATH,
        status_code=302,
        response_class=RedirectResponse,
        openapi_extra={
            "x-configuration": "ASTRABOX_WEB_IDENTITY=oidc",
            "parameters": [
                query_parameter(name, "string", "OIDC authorization response parameter.")
                for name in ("code", "state", "error", "error_description")
            ]
            + [
                {
                    "name": FLOW_COOKIE,
                    "in": "cookie",
                    "required": False,
                    "schema": {"type": "string"},
                    "description": "Signed state/PKCE flow cookie required on successful callbacks.",
                }
            ],
        },
        responses={
            302: {
                "description": "Redirect to the console; sets astrabox_session and deletes the flow cookie."
            },
            **{
                status: {
                    "description": "OIDC flow failed.",
                    "content": {
                        "application/json": {
                            "schema": object_schema(
                                {
                                    "success": {"type": "boolean", "const": False},
                                    "code": {"const": "AUTH_FLOW_FAILED"},
                                    "message": {"type": "string"},
                                },
                                required=("success", "code", "message"),
                            )
                        }
                    },
                }
                for status in (400, 401, 502)
            },
        },
    )
    async def auth_callback(request: Request) -> Response:
        error = str(request.query_params.get("error") or "").strip()
        if error:
            description = str(request.query_params.get("error_description") or "").strip()
            return _auth_error(401, f"identity provider rejected the login: {error} {description}".strip())

        code = str(request.query_params.get("code") or "").strip()
        state = str(request.query_params.get("state") or "").strip()
        flow_cookie = str(request.cookies.get(FLOW_COOKIE) or "").strip()
        restart = public_path(_LOGIN_PATH)
        if not code or not state or not flow_cookie:
            return _auth_error(400, f"auth callback missing code/state/flow cookie — restart at {restart}")
        try:
            flow = verify_flow_token(flow_cookie)
        except jwt.PyJWTError as exc:
            return _auth_error(401, f"login flow expired or invalid ({exc}) — restart at {restart}")
        if not hmac.compare_digest(str(flow.get("state") or ""), state):
            return _auth_error(401, f"state mismatch — restart at {restart}")

        document = await discover(config)
        token_endpoint = config.to_internal(str(document["token_endpoint"]))
        async with managed_async_client(
            httpx_module=httpx,
            name="oidc_auth",
            timeout=15.0,
        ) as client:
            token_response = await client.post(
                token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": _redirect_uri(request, config),
                    "client_id": config.client_id,
                    "client_secret": config.client_secret,
                    "code_verifier": str(flow.get("cv") or ""),
                },
                timeout=15.0,
            )
        if token_response.status_code != 200:
            logger.warning(
                "oidc token exchange failed: status=%s body=%s",
                token_response.status_code,
                token_response.text[:400],
            )
            return _auth_error(502, f"token exchange failed with status {token_response.status_code}")
        id_token = str((token_response.json() or {}).get("id_token") or "").strip()
        if not id_token:
            return _auth_error(502, "identity provider returned no id_token")

        jwks_uri = config.to_internal(str(document["jwks_uri"]))

        def _verify() -> dict[str, Any]:
            signing_key = _jwks_client_for_uri(jwks_uri).get_signing_key_from_jwt(id_token)
            return jwt.decode(
                id_token,
                signing_key.key,
                algorithms=["RS256", "ES256"],
                audience=config.client_id,
                issuer=config.issuer,
                leeway=30,
            )

        try:
            claims = await asyncio.to_thread(_verify)
        except jwt.PyJWTError as exc:
            logger.warning("oidc id_token verification failed: %s", exc)
            return _auth_error(401, f"id_token verification failed: {exc}")

        try:
            require_casdoor_organization(claims, config)
        except OidcIdentityRejected as exc:
            return _identity_rejected(exc)

        user_id = str(claims.get("sub") or "").strip()
        if not user_id:
            return _auth_error(401, "id_token carries no subject")
        # displayName first: Casdoor carries the human name there and puts the
        # login name in `name`; standard IdPs use `name`/`preferred_username`.
        display_name = (
            str(claims.get("displayName") or "").strip()
            or str(claims.get("name") or "").strip()
            or str(claims.get("preferred_username") or "").strip()
            or None
        )
        avatar_url = (
            str(claims.get("picture") or "").strip()
            or str(claims.get("avatar") or "").strip()
            or None
        )
        session_token = mint_session_token(
            user_id=user_id,
            email=str(claims.get("email") or "").strip() or None,
            display_name=display_name,
            roles=roles_from_claims(claims, config),
            casdoor_organization=(
                str(claims.get("owner") or "").strip()
                if config.casdoor_organization
                else ""
            ),
            avatar_url=avatar_url,
        )
        response = RedirectResponse(
            public_path(_safe_next(str(flow.get("next") or "/"))), status_code=302
        )
        response.set_cookie(
            SESSION_COOKIE,
            session_token,
            httponly=True,
            samesite="lax",
            secure=_cookie_secure(request, config),
            # Scoped to the console, so the session is not sent to other
            # applications on the same host, and a second deployment below
            # another prefix keeps its own session.
            path=public_path_prefix() or "/",
        )
        response.delete_cookie(FLOW_COOKIE, path=public_path(_FLOW_COOKIE_PATH))
        return response

    @app.post(
        "/api/v1/auth/logout",
        status_code=204,
        response_class=Response,
        openapi_extra={"x-configuration": "ASTRABOX_WEB_IDENTITY=oidc"},
    )
    async def auth_logout(request: Request) -> Response:
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, path=public_path_prefix() or "/")
        return response

    @app.get(
        "/api/v1/auth/session",
        response_class=JSONResponse,
        openapi_extra={"x-configuration": "ASTRABOX_WEB_IDENTITY=oidc"},
        responses={
            200: {
                "content": {
                    "application/json": {
                        "schema": {
                            "oneOf": [
                                object_schema(
                                    {"authenticated": {"const": False}}, required=("authenticated",)
                                ),
                                object_schema(
                                    {
                                        "authenticated": {"const": True},
                                        "user": object_schema(
                                            {
                                                "user_id": {"type": "string"},
                                                "display_name": {"type": ["string", "null"]},
                                                "email": {"type": ["string", "null"]},
                                                "roles": {"type": "array", "items": {"type": "string"}},
                                            },
                                            required=("user_id", "display_name", "email", "roles"),
                                        ),
                                        "links": object_schema(
                                            {
                                                "account": {"type": "string"},
                                                "billing": {"type": "string"},
                                                "support": {"type": "string"},
                                            },
                                            additional_properties=False,
                                        ),
                                        "settings_extension": object_schema(
                                            {
                                                "script_url": {"type": "string"},
                                                "css_url": {"type": "string"},
                                                "sections": {
                                                    "type": "array",
                                                    "items": object_schema(
                                                        {
                                                            "id": {"type": "string"},
                                                            "label": {"type": "string"},
                                                            "label_zh": {"type": "string"},
                                                            "icon": {
                                                                "type": "string",
                                                                "enum": sorted(_SETTINGS_SECTION_ICONS),
                                                            },
                                                            "order": {"type": "integer"},
                                                        },
                                                        required=("id", "label", "icon"),
                                                        additional_properties=False,
                                                    ),
                                                },
                                            },
                                            required=("script_url", "sections"),
                                            additional_properties=False,
                                        ),
                                    },
                                    required=("authenticated", "user"),
                                ),
                            ]
                        }
                    }
                }
            }
        },
    )
    async def auth_session(request: Request) -> JSONResponse:
        """Session probe for the console: which user, if any. Never 401s —
        the frontend uses it to decide whether to show the sign-in state."""
        token = str(request.cookies.get(SESSION_COOKIE) or "").strip()
        if not token:
            return JSONResponse({"authenticated": False})
        try:
            claims = verify_session_token(
                token, casdoor_organization=config.casdoor_organization
            )
        except jwt.PyJWTError:
            return JSONResponse({"authenticated": False})
        payload: dict[str, Any] = {
            "authenticated": True,
            "user": {
                "user_id": str(claims.get("sub") or ""),
                "display_name": claims.get("name"),
                "email": claims.get("email"),
                "roles": list(claims.get("roles") or []),
            },
        }
        links = _resolve_session_links(request.app)
        if links:
            payload["links"] = links
        settings_extension = _resolve_settings_extension(request.app)
        if settings_extension:
            payload["settings_extension"] = settings_extension
        return JSONResponse(payload)
