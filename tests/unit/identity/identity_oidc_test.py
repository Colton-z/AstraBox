"""Built-in OIDC login: session/flow tokens, the resolver, the routes, the guard.

Conventions mirror ``tests/unit/identity/identity_sso_test.py``: config is read at
construction/registration, so every test sets env via ``monkeypatch.setenv``
and builds fresh; the module-level session-secret cache is reset per test.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import astrabox.api.routes.auth as auth_routes
import astrabox.identity.oidc as identity_oidc
import astrabox.providers.identity_oidc as oidc
from astrabox.common.utils.errors import APIError
from astrabox.identity.session_signing import reset_session_signing_cache


_SESSION_SECRET = "unit-test-session-secret-0123456789abcdef"
_REAL_ASYNC_CLIENT = httpx.AsyncClient

_OIDC_ENV_VARS = (
    "ASTRABOX_OIDC_ISSUER",
    "ASTRABOX_OIDC_INTERNAL_ISSUER",
    "ASTRABOX_OIDC_CLIENT_ID",
    "ASTRABOX_OIDC_CLIENT_SECRET",
    "ASTRABOX_OIDC_CLIENT_SECRET_FILE",
    "ASTRABOX_OIDC_API_CLIENT_ID",
    "ASTRABOX_OIDC_API_CLIENT_SECRET",
    "ASTRABOX_OIDC_API_CLIENT_SECRET_FILE",
    "ASTRABOX_OIDC_SCOPES",
    "ASTRABOX_OIDC_GROUPS_CLAIM",
    "ASTRABOX_OIDC_ADMIN_GROUP",
    "ASTRABOX_OIDC_STRICT",
    "ASTRABOX_OIDC_REDIRECT_URL",
    "ASTRABOX_AUTH_SESSION_SECRET",
    "ASTRABOX_AUTH_SESSION_TTL_SECONDS",
    "ASTRABOX_CASDOOR_ORGANIZATION",
    "ASTRABOX_ACCOUNT_URL",
    "ASTRABOX_BILLING_URL",
    "ASTRABOX_SUPPORT_URL",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    for name in _OIDC_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ASTRABOX_AUTH_SESSION_SECRET", _SESSION_SECRET)
    reset_session_signing_cache()
    oidc._discovery_cache.clear()
    identity_oidc._jwks_clients.clear()
    yield
    reset_session_signing_cache()
    oidc._discovery_cache.clear()
    identity_oidc._jwks_clients.clear()


def _set_oidc_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRABOX_OIDC_ISSUER", "https://idp.example.com")
    monkeypatch.setenv("ASTRABOX_OIDC_CLIENT_ID", "astrabox-console")
    monkeypatch.setenv("ASTRABOX_OIDC_CLIENT_SECRET", "s3cret")


# ── session / flow tokens ──────────────────────────────────────────────────


def test_session_token_rejects_tamper_and_expiry():
    with pytest.raises(jwt.PyJWTError):
        oidc.verify_session_token(
            jwt.encode({"use": "session", "sub": "u"}, "wrong-secret-0123456789abcdef-pad", algorithm="HS256"),
            casdoor_organization="",
        )
    expired = jwt.encode(
        {"use": "session", "sub": "u", "exp": int(time.time()) - 10},
        _SESSION_SECRET,
        algorithm="HS256",
    )
    with pytest.raises(jwt.PyJWTError):
        oidc.verify_session_token(expired, casdoor_organization="")


def test_flow_and_session_tokens_are_not_interchangeable():
    flow = oidc.mint_flow_token(state="s", code_verifier="v", next_url="/x")
    with pytest.raises(jwt.PyJWTError):
        oidc.verify_session_token(flow, casdoor_organization="")
    session = oidc.mint_session_token(
        user_id="u", email=None, display_name=None, roles=[], casdoor_organization=""
    )
    with pytest.raises(jwt.PyJWTError):
        oidc.verify_flow_token(session)


def test_roles_map_org_prefixed_groups(monkeypatch: pytest.MonkeyPatch):
    """IdPs prefix groups with a container path — Casdoor ``org/group``,
    Keycloak ``/group`` — and membership must still map (verified against a
    real Casdoor 3.128 id_token, which emits ``astrabox/astrabox-admin``)."""
    _set_oidc_env(monkeypatch)
    config = oidc.OidcProviderConfig.load()
    assert oidc.roles_from_claims({"groups": ["astrabox/astrabox-admin"]}, config) == ["admin"]
    assert oidc.roles_from_claims({"groups": ["/astrabox-admin"]}, config) == ["admin"]
    assert oidc.roles_from_claims({"groups": ["astrabox-admin"]}, config) == ["admin"]
    assert oidc.roles_from_claims({"groups": ["astrabox/other"]}, config) == []
    assert oidc.roles_from_claims({}, config) == []


def test_pkce_pair_is_s256():
    import base64
    import hashlib

    verifier, challenge = oidc.make_pkce_pair()
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    assert challenge == base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


# ── the resolver ───────────────────────────────────────────────────────────


async def test_resolver_absent_credential_strict_401(monkeypatch: pytest.MonkeyPatch):
    _set_oidc_env(monkeypatch)
    resolver = oidc.OidcSessionWebIdentityResolver()
    with pytest.raises(APIError) as excinfo:
        await resolver.resolve({})
    assert excinfo.value.status_code == 401
    assert excinfo.value.code == "AUTH_REQUIRED"
    # The console branches on this refusal to send someone to sign in, so the
    # envelope has to say the caller owns the next move. An unregistered code
    # would answer `unregistered`/`platform` and describe a broken deployment.
    envelope = excinfo.value.to_error_envelope()
    assert envelope["category"] == "auth"
    assert envelope["owner"] == "client"
    assert envelope["retryable"] is False


async def test_resolver_invalid_session_is_hard_401_even_lenient(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_oidc_env(monkeypatch)
    monkeypatch.setenv("ASTRABOX_OIDC_STRICT", "false")
    resolver = oidc.OidcSessionWebIdentityResolver()
    with pytest.raises(APIError):
        await resolver.resolve({"cookie": f"{oidc.SESSION_COOKIE}=not-a-jwt"})


async def test_api_client_configuration_does_not_scope_browser_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_oidc_env(monkeypatch)
    monkeypatch.setenv("ASTRABOX_OIDC_API_CLIENT_ID", "astrabox-api")
    monkeypatch.setenv("ASTRABOX_OIDC_API_CLIENT_SECRET", "api-secret")
    resolver = oidc.OidcSessionWebIdentityResolver()
    token = oidc.mint_session_token(
        user_id="browser-admin",
        email=None,
        display_name="Browser Admin",
        roles=["admin"],
        casdoor_organization="",
    )

    context = await resolver.resolve({"cookie": f"{oidc.SESSION_COOKIE}={token}"})

    assert context is not None
    assert context.user_id == "browser-admin"
    assert context.roles == ["admin"]
    assert context.api_scopes is None


# ── what a UserInfo answer means ───────────────────────────────────────────


def _userinfo_resolver(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> oidc.OidcSessionWebIdentityResolver:
    """A resolver whose UserInfo hop is the only thing stubbed.

    Seeds the discovery cache and swaps the transport, so `handler` answers the
    real `principal_from_access_token` and the branch under test is the one
    that ships. Stubbing `principal_from_access_token` itself would decide the
    outcome in the test instead of reading it.
    """
    _set_oidc_env(monkeypatch)
    oidc._discovery_cache["https://idp.example.com"] = {
        **_DISCOVERY,
        "userinfo_endpoint": "https://idp.example.com/userinfo",
    }
    transport = httpx.MockTransport(handler)

    def _mock_async_client(**kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        # `_REAL_ASYNC_CLIENT`, not `httpx.AsyncClient`: patching the attribute
        # patches the shared module, so reading it here inside a loop would
        # capture the previous iteration's mock and keep its transport.
        return _REAL_ASYNC_CLIENT(**kwargs)

    monkeypatch.setattr(identity_oidc.httpx, "AsyncClient", _mock_async_client)
    return oidc.OidcSessionWebIdentityResolver()


async def test_a_rejected_token_asks_the_caller_for_a_new_one(
    monkeypatch: pytest.MonkeyPatch,
):
    resolver = _userinfo_resolver(
        monkeypatch, lambda request: httpx.Response(401, json={"error": "invalid_token"})
    )

    with pytest.raises(APIError) as caught:
        await resolver.resolve({"authorization": "Bearer stale-token"})

    envelope = caught.value.to_error_envelope()
    assert envelope["code"] == "AUTH_REQUIRED"
    assert envelope["status_code"] == 401
    assert envelope["owner"] == "client"


# ── what an RFC 7662 introspection answer means ───────────────────────────


def _introspection_resolver(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> oidc.OidcSessionWebIdentityResolver:
    _set_oidc_env(monkeypatch)
    monkeypatch.setenv("ASTRABOX_OIDC_API_CLIENT_ID", "astrabox-api")
    monkeypatch.setenv("ASTRABOX_OIDC_API_CLIENT_SECRET", "api-secret")
    oidc._discovery_cache["https://idp.example.com"] = {
        **_DISCOVERY,
        "introspection_endpoint": "https://idp.example.com/oauth/introspect",
    }
    transport = httpx.MockTransport(handler)

    def _mock_async_client(**kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(**kwargs)

    monkeypatch.setattr(identity_oidc.httpx, "AsyncClient", _mock_async_client)
    return oidc.OidcSessionWebIdentityResolver()


async def test_active_api_token_preserves_scopes_and_maps_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url == "https://idp.example.com/oauth/introspect"
        assert request.headers["authorization"] == "Basic YXN0cmFib3gtYXBpOmFwaS1zZWNyZXQ="
        assert parse_qs(request.content.decode()) == {
            "token": ["short-lived-token"],
            "token_type_hint": ["access_token"],
        }
        return httpx.Response(
            200,
            json={
                "active": True,
                "sub": "admin/astrabox-api",
                "username": "astrabox-api",
                "aud": ["astrabox-api"],
                "client_id": "astrabox-api",
                "scope": "astrabox:read astrabox:admin astrabox:read",
            },
        )

    resolver = _introspection_resolver(monkeypatch, answer)

    context = await resolver.resolve(
        {"authorization": "Bearer short-lived-token"}
    )

    assert context is not None
    assert context.user_id == "admin/astrabox-api"
    assert context.display_name == "astrabox-api"
    assert context.api_scopes == ["astrabox:read", "astrabox:admin"]
    assert context.roles == ["admin"]


async def test_inactive_api_token_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver = _introspection_resolver(
        monkeypatch, lambda request: httpx.Response(200, json={"active": False})
    )

    with pytest.raises(APIError) as caught:
        await resolver.resolve({"authorization": "Bearer rejected-token"})

    assert caught.value.code == "AUTH_REQUIRED"
    assert caught.value.status_code == 401


async def test_client_id_is_the_stable_identity_when_introspection_omits_sub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver = _introspection_resolver(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={
                "active": True,
                "client_id": "astrabox-api",
                "aud": ["astrabox-api"],
                "scope": "astrabox:read",
            },
        ),
    )

    context = await resolver.resolve({"authorization": "Bearer client-token"})

    assert context is not None
    assert context.user_id == "oauth-client:astrabox-api"
    assert context.display_name == "astrabox-api"
    assert context.api_scopes == ["astrabox:read"]


# ── routes ─────────────────────────────────────────────────────────────────


_DISCOVERY = {
    "authorization_endpoint": "https://idp.example.com/oauth/authorize",
    "token_endpoint": "https://idp.example.com/oauth/token",
    "jwks_uri": "https://idp.example.com/jwks",
}


def _client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    _set_oidc_env(monkeypatch)

    async def _fake_discover(config: Any) -> dict[str, Any]:
        return dict(_DISCOVERY)

    monkeypatch.setattr(auth_routes, "discover", _fake_discover)
    auth_routes._registered_on = None
    app = FastAPI()
    auth_routes.register_auth_routes(app)
    return TestClient(app, base_url="http://console.local")


def test_login_redirects_with_pkce_and_flow_cookie(monkeypatch: pytest.MonkeyPatch):
    client = _client(monkeypatch)
    response = client.get(
        "/api/v1/auth/login", params={"next": "/sessions"}, follow_redirects=False
    )
    assert response.status_code == 302
    location = urlparse(response.headers["location"])
    params = parse_qs(location.query)
    assert location.netloc == "idp.example.com"
    assert params["response_type"] == ["code"]
    assert params["client_id"] == ["astrabox-console"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["redirect_uri"] == ["http://console.local/api/v1/auth/callback"]
    flow_cookie = response.cookies.get(oidc.FLOW_COOKIE)
    assert flow_cookie
    flow = oidc.verify_flow_token(flow_cookie)
    assert flow["state"] == params["state"][0]
    assert flow["next"] == "/sessions"


def test_https_redirect_override_marks_the_flow_cookie_secure_behind_http_proxy(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv(
        "ASTRABOX_OIDC_REDIRECT_URL",
        "https://console.example.com/api/v1/auth/callback",
    )
    client = _client(monkeypatch)

    response = client.get("/api/v1/auth/login", follow_redirects=False)

    assert response.status_code == 302
    assert "; secure" in response.headers["set-cookie"].lower()
    params = parse_qs(urlparse(response.headers["location"]).query)
    assert params["redirect_uri"] == [
        "https://console.example.com/api/v1/auth/callback"
    ]


def test_login_rejects_offsite_next(monkeypatch: pytest.MonkeyPatch):
    client = _client(monkeypatch)
    response = client.get(
        "/api/v1/auth/login",
        params={"next": "https://evil.example.com/"},
        follow_redirects=False,
    )
    flow = oidc.verify_flow_token(response.cookies[oidc.FLOW_COOKIE])
    assert flow["next"] == "/"


def test_callback_rejects_state_mismatch(monkeypatch: pytest.MonkeyPatch):
    client = _client(monkeypatch)
    flow = oidc.mint_flow_token(state="expected", code_verifier="v", next_url="/")
    client.cookies.set(oidc.FLOW_COOKIE, flow)
    response = client.get(
        "/api/v1/auth/callback",
        params={"code": "c", "state": "different"},
        follow_redirects=False,
    )
    assert response.status_code == 401


def test_callback_missing_flow_cookie_400(monkeypatch: pytest.MonkeyPatch):
    client = _client(monkeypatch)
    response = client.get(
        "/api/v1/auth/callback", params={"code": "c", "state": "s"}, follow_redirects=False
    )
    assert response.status_code == 400


# ── Casdoor organization ────────────────────────────────────────────────────
#
# Casdoor lets the users of its `built-in` organization, its global
# administrators, sign in to every application, and names a user's organization
# in the `owner` claim of the JWTs it issues. The claim shapes below are the
# ones casbin/casdoor:3.128.0 issued on a real deployment: its introspection
# and UserInfo answers carry no `owner`, and a client-credentials token has
# `type` "application" and the owner `admin`.

_ISSUER = "https://idp.example.com"


def _casdoor_signing_key() -> Any:
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _casdoor_jwt(private_key: Any, **claims: Any) -> str:
    return jwt.encode(
        {"iss": _ISSUER, "exp": int(time.time()) + 300, **claims},
        private_key,
        algorithm="RS256",
    )


def _serve_casdoor_keys(monkeypatch: pytest.MonkeyPatch, private_key: Any) -> None:
    class _SigningKey:
        key = private_key.public_key()

    class _JwkClient:
        def __init__(self, url: str):
            assert url == "https://idp.example.com/jwks"

        def get_signing_key_from_jwt(self, token: str) -> Any:
            return _SigningKey()

    monkeypatch.setattr(jwt, "PyJWKClient", _JwkClient)


def _casdoor_user(owner: str, groups: list[str] | None = None) -> dict[str, Any]:
    return {
        "owner": owner,
        "name": "admin",
        "sub": f"{owner}-admin-id",
        "type": "normal-user",
        "aud": ["astrabox-console"],
        "azp": "astrabox-console",
        "groups": groups or [],
    }


def _introspected(request: httpx.Request, *, sub: str, client_id: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "active": True,
            "sub": sub,
            "client_id": client_id,
            "username": "admin",
            "scope": "openid astrabox:read astrabox:admin",
        },
    )


@pytest.mark.parametrize(
    ("owner", "accepted"), [("astrabox", True), ("built-in", False), ("partners", False)]
)
async def test_a_casdoor_api_token_counts_only_for_the_configured_organization(
    monkeypatch: pytest.MonkeyPatch, owner: str, accepted: bool
) -> None:
    """Casdoor issues any signed-in user an API-scoped token for the console app."""

    key = _casdoor_signing_key()
    token = _casdoor_jwt(key, **_casdoor_user(owner))
    resolver = _introspection_resolver(
        monkeypatch,
        lambda request: _introspected(
            request, sub=f"{owner}-admin-id", client_id="astrabox-console"
        ),
    )
    monkeypatch.setenv("ASTRABOX_CASDOOR_ORGANIZATION", "astrabox")
    resolver = oidc.OidcSessionWebIdentityResolver()
    _serve_casdoor_keys(monkeypatch, key)

    if accepted:
        context = await resolver.resolve({"authorization": f"Bearer {token}"})
        assert context is not None
        assert context.user_id == "astrabox-admin-id"
        return
    with pytest.raises(APIError) as caught:
        await resolver.resolve({"authorization": f"Bearer {token}"})
    assert caught.value.code == "IDENTITY_ORGANIZATION_REJECTED"
    assert caught.value.status_code == 403
    assert repr(owner) in caught.value.message


def _console_token_resolver(
    monkeypatch: pytest.MonkeyPatch, groups: list[str]
) -> tuple[oidc.OidcSessionWebIdentityResolver, str]:
    """A Casdoor user's own token, issued to the console's client, asking for
    every AstraBox scope: Casdoor grants a user any scope requested there."""

    key = _casdoor_signing_key()
    token = _casdoor_jwt(
        key, **_casdoor_user("astrabox", groups), scope="openid astrabox:read astrabox:admin"
    )
    _introspection_resolver(
        monkeypatch,
        lambda request: _introspected(
            request, sub="astrabox-admin-id", client_id="astrabox-console"
        ),
    )
    monkeypatch.setenv("ASTRABOX_CASDOOR_ORGANIZATION", "astrabox")
    resolver = oidc.OidcSessionWebIdentityResolver()
    _serve_casdoor_keys(monkeypatch, key)
    return resolver, token


@pytest.mark.parametrize(
    ("groups", "roles"), [([], []), (["astrabox/astrabox-admin"], ["admin"])]
)
async def test_a_users_token_carries_the_users_role_not_the_scopes_it_asked_for(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    groups: list[str],
    roles: list[str],
) -> None:
    resolver, token = _console_token_resolver(monkeypatch, groups)

    with caplog.at_level("WARNING", logger="astrabox.identity.oidc"):
        context = await resolver.resolve({"authorization": f"Bearer {token}"})

    assert context is not None
    assert context.roles == roles
    # A browser identity: the role gates the admin surface, no scope list does.
    assert context.api_scopes is None
    assert "ignoring scopes astrabox:read astrabox:admin" in caplog.text


@pytest.mark.parametrize(
    ("groups", "method", "path", "outcome"),
    [
        ([], "GET", "/api/v1/admin/system/overview", "ADMIN_ROLE_REQUIRED"),
        ([], "GET", "/api/v1/agents", "reached"),
        (["astrabox/astrabox-admin"], "GET", "/api/v1/admin/system/overview", "reached"),
        ([], "DELETE", "/api/v1/admin/runtime-profiles/research", "ADMIN_ROLE_REQUIRED"),
        (["astrabox/astrabox-admin"], "DELETE", "/api/v1/admin/runtime-profiles/research", "reached"),
    ],
    ids=[
        "member-admin-route", "member-own-route", "administrator-admin-route",
        "member-environment-delete", "administrator-environment-delete",
    ],
)
async def test_the_admin_surface_follows_the_users_groups_not_the_tokens_scopes(
    monkeypatch: pytest.MonkeyPatch, groups: list[str], method: str, path: str, outcome: str
) -> None:
    from astrabox.web.identity_middleware import WebIdentityMiddleware

    resolver, token = _console_token_resolver(monkeypatch, groups)
    reached: list[str] = []
    sent: list[dict[str, Any]] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        reached.append(scope["path"])

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def receive() -> dict[str, Any]:  # pragma: no cover - not pulled
        return {"type": "http.request"}

    await WebIdentityMiddleware(app, resolver)(
        {
            "type": "http",
            "method": method,
            "path": path,
            "headers": [(b"authorization", f"Bearer {token}".encode())],
        },
        receive,
        send,
    )

    if outcome == "reached":
        assert reached == [path]
        return
    assert reached == []
    assert sent[0]["status"] == 403
    assert outcome.encode() in sent[1]["body"]


async def test_a_token_issued_to_another_client_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither the user's own token nor the API client's: any other application
    registered at the provider could otherwise act as a user here."""

    resolver = _introspection_resolver(
        monkeypatch,
        lambda request: _introspected(request, sub="u-7", client_id="some-other-app"),
    )

    with pytest.raises(APIError) as caught:
        await resolver.resolve({"authorization": "Bearer other-apps-token"})

    assert caught.value.code == "IDENTITY_ORGANIZATION_REJECTED"
    assert "'some-other-app'" in caught.value.message


@pytest.mark.parametrize(("client", "accepted"), [("astrabox-api", True), ("other-app", False)])
async def test_a_casdoor_client_token_counts_only_from_the_configured_api_client(
    monkeypatch: pytest.MonkeyPatch, client: str, accepted: bool
) -> None:
    key = _casdoor_signing_key()
    token = _casdoor_jwt(
        key,
        owner="admin",
        name=client,
        sub=f"admin/{client}",
        type="application",
        aud=[client],
        azp=client,
    )
    _introspection_resolver(
        monkeypatch,
        lambda request: _introspected(request, sub=f"admin/{client}", client_id=client),
    )
    monkeypatch.setenv("ASTRABOX_CASDOOR_ORGANIZATION", "astrabox")
    resolver = oidc.OidcSessionWebIdentityResolver()
    _serve_casdoor_keys(monkeypatch, key)

    if accepted:
        context = await resolver.resolve({"authorization": f"Bearer {token}"})
        assert context is not None
        assert context.user_id == "admin/astrabox-api"
        return
    with pytest.raises(APIError) as caught:
        await resolver.resolve({"authorization": f"Bearer {token}"})
    assert caught.value.code == "IDENTITY_ORGANIZATION_REJECTED"


async def test_a_userinfo_token_from_another_casdoor_organization_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = _casdoor_signing_key()
    token = _casdoor_jwt(key, **_casdoor_user("built-in"))
    _userinfo_resolver(
        monkeypatch,
        lambda request: httpx.Response(200, json={"sub": "built-in-admin-id", "name": "Admin"}),
    )
    monkeypatch.setenv("ASTRABOX_CASDOOR_ORGANIZATION", "astrabox")
    resolver = oidc.OidcSessionWebIdentityResolver()
    _serve_casdoor_keys(monkeypatch, key)

    with pytest.raises(APIError) as caught:
        await resolver.resolve({"authorization": f"Bearer {token}"})

    assert caught.value.code == "IDENTITY_ORGANIZATION_REJECTED"


def _casdoor_callback(
    monkeypatch: pytest.MonkeyPatch, id_token_claims: dict[str, Any]
) -> Any:
    private_key = _casdoor_signing_key()
    id_token = _casdoor_jwt(private_key, **id_token_claims)
    public_key = private_key.public_key()

    class _SigningKey:
        key = public_key

    class _JwkClient:
        def __init__(self, url: str):
            pass

        def get_signing_key_from_jwt(self, token: str) -> Any:
            return _SigningKey()

    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"id_token": id_token})
    )

    def _mock_async_client(**kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(**kwargs)

    monkeypatch.setenv("ASTRABOX_CASDOOR_ORGANIZATION", "astrabox")
    client = _client(monkeypatch)
    monkeypatch.setattr(auth_routes, "PyJWKClient", _JwkClient)
    monkeypatch.setattr(auth_routes.httpx, "AsyncClient", _mock_async_client)
    client.cookies.set(
        oidc.FLOW_COOKIE, oidc.mint_flow_token(state="st", code_verifier="v", next_url="/")
    )
    return client.get(
        "/api/v1/auth/callback", params={"code": "c", "state": "st"}, follow_redirects=False
    )


def test_a_casdoor_login_from_another_organization_gets_no_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _casdoor_callback(
        monkeypatch, {**_casdoor_user("built-in"), "aud": "astrabox-console"}
    )

    assert response.status_code == 403
    assert response.json()["code"] == "IDENTITY_ORGANIZATION_REJECTED"
    assert oidc.SESSION_COOKIE not in response.cookies


def _session_without_organization() -> str:
    """A session in the shape sign-ins minted before they recorded the
    organization: the same claims under the same key, with none named."""

    now = int(time.time())
    return jwt.encode(
        {
            "use": "session",
            "sub": "built-in-admin-id",
            "email": None,
            "name": "Admin",
            "roles": ["admin"],
            "iat": now,
            "exp": now + 7 * 24 * 3600,
        },
        _SESSION_SECRET,
        algorithm="HS256",
    )


@pytest.mark.parametrize("organization", [None, "built-in"])
async def test_a_session_not_issued_for_the_organization_must_sign_in_again(
    monkeypatch: pytest.MonkeyPatch, organization: str | None
) -> None:
    """An unexpired session that never met the organization check would stay
    valid for its whole lifetime; signing in again is what applies the check."""

    _set_oidc_env(monkeypatch)
    monkeypatch.setenv("ASTRABOX_CASDOOR_ORGANIZATION", "astrabox")
    resolver = oidc.OidcSessionWebIdentityResolver()
    if organization is None:
        token = _session_without_organization()
    else:
        token = oidc.mint_session_token(
            user_id="built-in-admin-id",
            email=None,
            display_name="Admin",
            roles=["admin"],
            casdoor_organization=organization,
        )

    with pytest.raises(APIError) as caught:
        await resolver.resolve({"cookie": f"{oidc.SESSION_COOKIE}={token}"})

    assert caught.value.status_code == 401
    assert caught.value.code == "AUTH_REQUIRED"
    assert "sign in again" in caught.value.message


def test_the_session_probe_signs_out_a_session_without_the_organization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRABOX_CASDOOR_ORGANIZATION", "astrabox")
    client = _client(monkeypatch)
    client.cookies.set(oidc.SESSION_COOKIE, _session_without_organization())

    assert client.get("/api/v1/auth/session").json() == {"authenticated": False}


def _signed_in_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    client = _client(monkeypatch)
    token = oidc.mint_session_token(
        user_id="user-1",
        email="user@example.com",
        display_name="User One",
        roles=["user"],
        casdoor_organization="",
    )
    client.cookies.set(oidc.SESSION_COOKIE, token)
    return client


def test_session_probe_omits_links_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _signed_in_client(monkeypatch)
    payload = client.get("/api/v1/auth/session").json()
    assert payload["authenticated"] is True
    assert payload["user"]["user_id"] == "user-1"
    assert "links" not in payload


def test_session_probe_returns_safe_relative_links_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRABOX_ACCOUNT_URL", "/account/settings")
    monkeypatch.setenv("ASTRABOX_BILLING_URL", "/billing?tab=plan")
    monkeypatch.setenv("ASTRABOX_SUPPORT_URL", "/support")
    client = _signed_in_client(monkeypatch)
    payload = client.get("/api/v1/auth/session").json()
    assert payload["links"] == {
        "account": "/account/settings",
        "billing": "/billing?tab=plan",
        "support": "/support",
    }


def test_session_probe_app_state_links_take_precedence_over_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRABOX_ACCOUNT_URL", "/env-account")
    monkeypatch.setenv("ASTRABOX_BILLING_URL", "/env-billing")
    monkeypatch.setenv("ASTRABOX_SUPPORT_URL", "/env-support")
    client = _signed_in_client(monkeypatch)
    client.app.state.auth_session_links = {
        "account": "/state-account",
        "extra": "/ignored",
    }
    assert client.get("/api/v1/auth/session").json()["links"] == {
        "account": "/state-account",
        "billing": "/env-billing",
        "support": "/env-support",
    }


def test_session_probe_invalid_app_state_override_does_not_fallback_to_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRABOX_ACCOUNT_URL", "/env-account")
    client = _signed_in_client(monkeypatch)
    client.app.state.auth_session_links = {"account": "https://evil.example/account"}
    payload = client.get("/api/v1/auth/session").json()
    assert "links" not in payload


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.com",
        "http://evil.com/account",
        "//evil.com",
        "//evil.com/account",
        "javascript:alert(1)",
        "/javascript:alert(1)",
        "/\\evil.com",
        "\\evil.com",
        "/account\r\nX-Test: 1",
        "/account\x00",
        "\t/account",
        "account",
        "   ",
        "",
    ],
)
def test_session_probe_rejects_unsafe_links(
    monkeypatch: pytest.MonkeyPatch, bad_url: str
) -> None:
    client = _signed_in_client(monkeypatch)
    # Test via app.state so embedded NUL bytes (disallowed by os.environ) are covered too.
    client.app.state.auth_session_links = {
        "account": bad_url,
        "billing": bad_url,
        "support": bad_url,
    }
    payload = client.get("/api/v1/auth/session").json()
    assert "links" not in payload
    if "\x00" not in bad_url:
        delattr(client.app.state, "auth_session_links")
        monkeypatch.setenv("ASTRABOX_ACCOUNT_URL", bad_url)
        monkeypatch.setenv("ASTRABOX_BILLING_URL", bad_url)
        monkeypatch.setenv("ASTRABOX_SUPPORT_URL", bad_url)
        assert "links" not in client.get("/api/v1/auth/session").json()


def test_session_probe_omits_links_when_signed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRABOX_ACCOUNT_URL", "/account")
    monkeypatch.setenv("ASTRABOX_BILLING_URL", "/billing")
    monkeypatch.setenv("ASTRABOX_SUPPORT_URL", "/support")
    client = _client(monkeypatch)
    assert client.get("/api/v1/auth/session").json() == {"authenticated": False}


def test_session_probe_openapi_schema_includes_optional_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(monkeypatch)
    schema = client.app.openapi()["paths"]["/api/v1/auth/session"]["get"]["responses"][
        "200"
    ]["content"]["application/json"]["schema"]
    signed_in_schema = schema["oneOf"][1]
    assert "links" not in signed_in_schema["required"]
    assert "settings_extension" not in signed_in_schema["required"]
    assert signed_in_schema["properties"]["links"] == {
        "type": "object",
        "properties": {
            "account": {"type": "string"},
            "billing": {"type": "string"},
            "support": {"type": "string"},
        },
        "additionalProperties": False,
    }
    ext_schema = signed_in_schema["properties"]["settings_extension"]
    assert ext_schema["required"] == ["script_url", "sections"]
    assert ext_schema["additionalProperties"] is False


def test_session_probe_returns_sanitized_settings_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _signed_in_client(monkeypatch)
    client.app.state.settings_extension = {
        "script_url": "/beta/settings-extension.js",
        "css_url": "/beta/settings-extension.css",
        "sections": [
            {
                "id": "account",
                "label": "Account",
                "label_zh": "账号与安全",
                "icon": "user",
                "order": 20,
            },
            {
                "id": "billing",
                "label": "Billing",
                "icon": "credit-card",
                "order": 30,
                "label_zh": "  ",
            },
            # Invalid entries are dropped without discarding valid siblings.
            {"id": "BAD_ID", "label": "Bad", "icon": "user"},
            {"id": "dup", "label": "First", "icon": "shield"},
            {"id": "dup", "label": "Second", "icon": "shield"},
            {"id": "bad-icon", "label": "Icon", "icon": "bomb"},
            {"id": "empty-label", "label": "   ", "icon": "settings"},
            {"id": "bool-order", "label": "Bool", "icon": "bar-chart", "order": True},
        ],
    }
    payload = client.get("/api/v1/auth/session").json()
    assert payload["settings_extension"] == {
        "script_url": "/beta/settings-extension.js",
        "css_url": "/beta/settings-extension.css",
        "sections": [
            {
                "id": "account",
                "label": "Account",
                "label_zh": "账号与安全",
                "icon": "user",
                "order": 20,
            },
            {
                "id": "billing",
                "label": "Billing",
                "icon": "credit-card",
                "order": 30,
            },
            {"id": "dup", "label": "First", "icon": "shield"},
            {"id": "bool-order", "label": "Bool", "icon": "bar-chart"},
        ],
    }


def test_session_probe_omits_settings_extension_when_unsafe_or_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _signed_in_client(monkeypatch)
    for bad in (
        None,
        "not-a-dict",
        {"script_url": "https://evil.example/ext.js", "sections": [{"id": "a", "label": "A", "icon": "user"}]},
        {"script_url": "//evil.example/ext.js", "sections": [{"id": "a", "label": "A", "icon": "user"}]},
        {"script_url": "/beta/ext.js", "sections": []},
        {"script_url": "/beta/ext.js", "sections": [{"id": "INVALID", "label": "A", "icon": "user"}]},
    ):
        client.app.state.settings_extension = bad
        payload = client.get("/api/v1/auth/session").json()
        assert "settings_extension" not in payload

    # Unsafe css_url is dropped while safe script_url + sections remain.
    client.app.state.settings_extension = {
        "script_url": "/beta/ext.js",
        "css_url": "javascript:alert(1)",
        "sections": [{"id": "support", "label": "Support", "icon": "life-buoy"}],
    }
    assert client.get("/api/v1/auth/session").json()["settings_extension"] == {
        "script_url": "/beta/ext.js",
        "sections": [{"id": "support", "label": "Support", "icon": "life-buoy"}],
    }


def test_session_probe_omits_settings_extension_when_signed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(monkeypatch)
    client.app.state.settings_extension = {
        "script_url": "/beta/settings-extension.js",
        "sections": [{"id": "account", "label": "Account", "icon": "user"}],
    }
    assert client.get("/api/v1/auth/session").json() == {"authenticated": False}


# ── the serve guard ────────────────────────────────────────────────────────


def test_guard_refuses_public_bind_without_auth(monkeypatch: pytest.MonkeyPatch):
    from astrabox.cli.serve import _guard_unauthenticated_bind

    monkeypatch.delenv("ASTRABOX_WEB_IDENTITY", raising=False)
    monkeypatch.delenv("ASTRABOX_ALLOW_UNAUTHENTICATED_BIND", raising=False)
    monkeypatch.setattr("os.path.exists", lambda path: False)
    with pytest.raises(SystemExit):
        _guard_unauthenticated_bind("0.0.0.0")


# ── avatar_url passthrough & backwards compatibility ───────────────────────


def test_principal_from_claims_extracts_avatar_url(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_oidc_env(monkeypatch)
    config = oidc.OidcProviderConfig.load()

    with_picture = identity_oidc.principal_from_claims(
        {"sub": "u-1", "picture": "https://cdn.example.com/p.png", "avatar": "https://cdn.example.com/a.png"},
        config,
    )
    assert with_picture.avatar_url == "https://cdn.example.com/p.png"

    with_avatar = identity_oidc.principal_from_claims(
        {"sub": "u-2", "avatar": "  https://cdn.example.com/a.png  "},
        config,
    )
    assert with_avatar.avatar_url == "https://cdn.example.com/a.png"

    without_avatar = identity_oidc.principal_from_claims({"sub": "u-3"}, config)
    assert without_avatar.avatar_url is None


def test_mint_session_token_avatar_url_backward_compat() -> None:
    legacy = oidc.mint_session_token(
        user_id="u-legacy", email=None, display_name="Legacy", roles=[], casdoor_organization=""
    )
    legacy_claims = oidc.verify_session_token(legacy, casdoor_organization="")
    assert legacy_claims["picture"] is None

    with_avatar = oidc.mint_session_token(
        user_id="u-avatar",
        email="a@example.com",
        display_name="Avatar",
        roles=["user"],
        casdoor_organization="",
        avatar_url="https://cdn.example.com/avatar.png",
    )
    avatar_claims = oidc.verify_session_token(with_avatar, casdoor_organization="")
    assert avatar_claims["picture"] == "https://cdn.example.com/avatar.png"


@pytest.mark.parametrize(
    ("extra_claims", "expected"),
    [
        ({}, None),
        ({"picture": "https://cdn.example.com/pic.png"}, "https://cdn.example.com/pic.png"),
        ({"avatar_url": "https://cdn.example.com/url.png"}, "https://cdn.example.com/url.png"),
        (
            {"picture": "https://cdn.example.com/pic.png", "avatar_url": "https://cdn.example.com/url.png"},
            "https://cdn.example.com/url.png",
        ),
        ({"picture": "   "}, None),
    ],
)
async def test_resolver_reads_avatar_url_from_session_claims(
    monkeypatch: pytest.MonkeyPatch,
    extra_claims: dict[str, Any],
    expected: str | None,
) -> None:
    _set_oidc_env(monkeypatch)
    resolver = oidc.OidcSessionWebIdentityResolver()
    now = int(time.time())
    token = jwt.encode(
        {
            "use": "session",
            "sub": "u-1",
            "name": "User",
            "roles": [],
            "iat": now,
            "exp": now + 3600,
            **extra_claims,
        },
        _SESSION_SECRET,
        algorithm="HS256",
    )
    ctx = await resolver.resolve({"cookie": f"{oidc.SESSION_COOKIE}={token}"})
    assert ctx is not None
    assert ctx.avatar_url == expected


async def test_resolver_bearer_userinfo_passes_avatar_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver = _userinfo_resolver(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={"sub": "u-bearer", "name": "Bearer", "picture": "https://cdn.example.com/b.png"},
        ),
    )
    ctx = await resolver.resolve({"authorization": "Bearer bearer-avatar-token"})
    assert ctx is not None
    assert ctx.avatar_url == "https://cdn.example.com/b.png"


async def test_casdoor_checks_fallback_avatar_from_access_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = _casdoor_signing_key()
    token = _casdoor_jwt(
        key,
        **_casdoor_user("astrabox"),
        avatar="https://cdn.example.com/casdoor.png",
    )
    _userinfo_resolver(
        monkeypatch,
        lambda request: httpx.Response(200, json={"sub": "astrabox-admin-id", "name": "Admin"}),
    )
    monkeypatch.setenv("ASTRABOX_CASDOOR_ORGANIZATION", "astrabox")
    resolver = oidc.OidcSessionWebIdentityResolver()
    _serve_casdoor_keys(monkeypatch, key)

    ctx = await resolver.resolve({"authorization": f"Bearer {token}"})
    assert ctx is not None
    assert ctx.avatar_url == "https://cdn.example.com/casdoor.png"


@pytest.mark.parametrize(
    ("claim_name", "url"),
    [
        ("picture", "https://cdn.example.com/id-pic.png"),
        ("avatar", "https://cdn.example.com/id-avatar.png"),
    ],
)
async def test_callback_forwards_avatar_claim_to_session_cookie(
    monkeypatch: pytest.MonkeyPatch,
    claim_name: str,
    url: str,
) -> None:
    response = _casdoor_callback(
        monkeypatch,
        {**_casdoor_user("astrabox"), "aud": "astrabox-console", claim_name: url},
    )
    assert response.status_code == 302
    session_token = response.cookies.get(oidc.SESSION_COOKIE)
    assert session_token
    resolver = oidc.OidcSessionWebIdentityResolver()
    ctx = await resolver.resolve({"cookie": f"{oidc.SESSION_COOKIE}={session_token}"})
    assert ctx is not None
    assert ctx.avatar_url == url
