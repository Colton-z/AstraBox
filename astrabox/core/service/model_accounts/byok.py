"""Universal BYOK model account presets, URL safety checks, discovery, and gateway routing.

Supports any provider slug matching ``^[a-z0-9][a-z0-9_-]{0,62}$`` with
built-in presets for common providers. When the deployment runs LiteLLM Proxy
(``ASTRABOX_LITELLM_SERVER_BASE_URL`` and ``LITELLM_MASTER_KEY`` are both set),
each BYOK account gets isolated ``byok/<account_id>/<model>`` routes and a
scoped virtual key restricted strictly to those models. Without the proxy,
accounts fall back to direct OpenAI-compatible routing using the stored
``base_url`` and encrypted API key at the egress boundary.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from astrabox.common.http_pool import managed_async_client
from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.providers.litellm_shared_auth import SANDBOX_INFERENCE_KEY_TYPE

logger = get_logger(__name__)

VENDOR_BYOK_API_KEY = "byok_api_key"
GATEWAY_VIRTUAL_KEY_SECRET = "gateway_virtual_key"
ALLOW_PRIVATE_URLS_ENV = "ASTRABOX_BYOK_ALLOW_PRIVATE_URLS"

PROVIDER_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_MODEL_ID_PATTERN = re.compile(r"^[\x21-\x7e]{1,256}$")
_BYOK_MODEL_REF_PATTERN = re.compile(r"^byok/([A-Za-z0-9_-]+)/([\x21-\x7e]{1,256})$")
_CHATGPT_MODEL_REF_PATTERN = re.compile(r"^chatgpt/([A-Za-z0-9_-]+)/([\x21-\x7e]{1,256})$")
_ANTHROPIC_MODEL_REF_PATTERN = re.compile(r"^anthropic/([A-Za-z0-9_-]+)/([\x21-\x7e]{1,256})$")
_HTTP_TIMEOUT_S = 15.0
MAX_BYOK_MODELS = 200
MAX_BYOK_GATEWAY_MODELS = 50

_DISALLOWED_HOSTNAMES = frozenset({
    "localhost",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "host.docker.internal",
})
_DISALLOWED_HOST_SUFFIXES = (".localhost", ".local", ".internal")


@dataclass(frozen=True)
class ByokProviderPreset:
    """Built-in defaults for a BYOK model provider slug."""

    provider_type: str
    display_name: str
    base_url: str
    default_models: tuple[str, ...] = ()
    litellm_provider: str | None = None

    @property
    def effective_litellm_provider(self) -> str:
        return self.litellm_provider or self.provider_type


BYOK_PROVIDER_PRESETS: dict[str, ByokProviderPreset] = {
    "deepseek": ByokProviderPreset(
        provider_type="deepseek",
        display_name="DeepSeek",
        base_url="https://api.deepseek.com/v1",
        default_models=("deepseek-chat", "deepseek-reasoner"),
    ),
    "openai": ByokProviderPreset(
        provider_type="openai",
        display_name="OpenAI",
        base_url="https://api.openai.com/v1",
        default_models=("gpt-5", "gpt-4.1", "o3-mini"),
    ),
    "gemini": ByokProviderPreset(
        provider_type="gemini",
        display_name="Google Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        default_models=("gemini-2.5-pro", "gemini-2.5-flash"),
    ),
    "openrouter": ByokProviderPreset(
        provider_type="openrouter",
        display_name="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
    ),
    "dashscope": ByokProviderPreset(
        provider_type="dashscope",
        display_name="Qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        litellm_provider="openai",
    ),
    "zai": ByokProviderPreset(
        provider_type="zai",
        display_name="Zhipu GLM",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        litellm_provider="openai",
    ),
    "moonshot": ByokProviderPreset(
        provider_type="moonshot",
        display_name="Moonshot (Kimi)",
        base_url="https://api.moonshot.cn/v1",
        litellm_provider="openai",
    ),
    "xai": ByokProviderPreset(
        provider_type="xai",
        display_name="xAI (Grok)",
        base_url="https://api.x.ai/v1",
    ),
    "groq": ByokProviderPreset(
        provider_type="groq",
        display_name="Groq",
        base_url="https://api.groq.com/openai/v1",
    ),
    "mistral": ByokProviderPreset(
        provider_type="mistral",
        display_name="Mistral",
        base_url="https://api.mistral.ai/v1",
    ),
    "together_ai": ByokProviderPreset(
        provider_type="together_ai",
        display_name="Together AI",
        base_url="https://api.together.xyz/v1",
    ),
    "fireworks_ai": ByokProviderPreset(
        provider_type="fireworks_ai",
        display_name="Fireworks AI",
        base_url="https://api.fireworks.ai/inference/v1",
    ),
    "openai_compatible": ByokProviderPreset(
        provider_type="openai_compatible",
        display_name="OpenAI-Compatible",
        base_url="",
        litellm_provider="openai",
    ),
}


def _invalid(message: str) -> APIError:
    return APIError(code="INVALID_REQUEST", message=message, status_code=400)


def _api_key_rejected(message: str, *, status_code: int = 401) -> APIError:
    code_status = status_code if status_code in (400, 401, 403, 409) else 401
    return APIError(
        code="MODEL_ACCOUNT_API_KEY_REJECTED",
        message=message,
        status_code=code_status,
    )


def _models_unavailable(account: str, message: str, *, retryable: bool = True) -> APIError:
    return APIError(
        code="MODEL_ACCOUNT_MODELS_UNAVAILABLE",
        message=f"model account {account!r}: {message}",
        status_code=502,
        retryable=retryable,
    )


def _allow_private_urls() -> bool:
    return str(os.environ.get(ALLOW_PRIVATE_URLS_ENV) or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def provider_display_name(provider_type: str | None) -> str:
    slug = str(provider_type or "").strip().lower()
    preset = BYOK_PROVIDER_PRESETS.get(slug)
    return preset.display_name if preset is not None else (slug or "Custom")


def normalize_provider_type(raw: str) -> str:
    slug = str(raw or "").strip().lower()
    if not slug or PROVIDER_SLUG_PATTERN.fullmatch(slug) is None:
        raise _invalid(
            "provider_type must match ^[a-z0-9][a-z0-9_-]{0,62}$ "
            "(lowercase letters, digits, '_' or '-')"
        )
    return slug


def normalize_model_ids(models: Sequence[str] | None) -> list[str]:
    if not models:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in models:
        model_id = str(raw or "").strip()
        if not model_id:
            continue
        if _MODEL_ID_PATTERN.fullmatch(model_id) is None:
            raise _invalid(
                f"invalid model id {model_id!r}: must be 1..256 printable ASCII characters with no whitespace"
            )
        if model_id not in seen:
            seen.add(model_id)
            result.append(model_id)
        if len(result) > MAX_BYOK_MODELS:
            raise _invalid(f"at most {MAX_BYOK_MODELS} model ids may be specified")
    return result


def parse_byok_model_ref(model_name: str | None) -> tuple[str, str] | None:
    """Parse ``byok/<account_id>/<model_id>`` into ``(account_id, model_id)``."""
    raw = str(model_name or "").strip()
    match = _BYOK_MODEL_REF_PATTERN.fullmatch(raw)
    if match is None:
        return None
    return match.group(1), match.group(2)


def chatgpt_model_ref(account_id: str, model_id: str) -> str:
    """Build a ``chatgpt/<account_id>/<model_id>`` routing reference."""
    return f"chatgpt/{str(account_id).strip()}/{str(model_id).strip()}"


def parse_chatgpt_model_ref(model_name: str | None) -> tuple[str, str] | None:
    """Parse ``chatgpt/<account_id>/<model_id>`` into ``(account_id, model_id)``."""
    raw = str(model_name or "").strip()
    match = _CHATGPT_MODEL_REF_PATTERN.fullmatch(raw)
    if match is None:
        return None
    return match.group(1), match.group(2)


def anthropic_model_ref(account_id: str, model_id: str) -> str:
    """Build an ``anthropic/<account_id>/<model_id>`` routing reference."""
    return f"anthropic/{str(account_id).strip()}/{str(model_id).strip()}"


def parse_anthropic_model_ref(model_name: str | None) -> tuple[str, str] | None:
    """Parse ``anthropic/<account_id>/<model_id>`` into ``(account_id, model_id)``."""
    raw = str(model_name or "").strip()
    match = _ANTHROPIC_MODEL_REF_PATTERN.fullmatch(raw)
    if match is None:
        return None
    return match.group(1), match.group(2)


def model_endpoint_key(model_name: str | None) -> tuple[str, str | None]:
    """Return a comparable endpoint key so cross-provider switches restart cleanly."""
    parsed = parse_byok_model_ref(model_name)
    if parsed is not None:
        return ("user_byok", parsed[0])
    parsed_chatgpt = parse_chatgpt_model_ref(model_name)
    if parsed_chatgpt is not None:
        return ("chatgpt_plan", parsed_chatgpt[0])
    parsed_anthropic = parse_anthropic_model_ref(model_name)
    if parsed_anthropic is not None:
        return ("anthropic_api_key", parsed_anthropic[0])
    return ("default", None)


def byok_gateway_base_url_for_engine(base_url: str, engine_kind: str | None) -> str:
    """Normalize a LiteLLM gateway base URL for an engine's path concatenation.

    - ``claude_code`` appends ``/v1/messages`` -> API root without ``/v1``.
    - ``codex`` appends ``/responses`` -> ``.../v1`` (never ``/v1/v1``).
    - ``pi`` / ``assistant`` (Hermes) / ``deepseek_harness`` / ``dsh_superagent``
      append OpenAI-compatible paths -> ``.../v1``.
    """
    cleaned = str(base_url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    kind = str(engine_kind or "").strip().lower()
    root = cleaned[:-3].rstrip("/") if cleaned.lower().endswith("/v1") else cleaned
    if kind == "claude_code":
        return root
    if kind in {"codex", "pi", "assistant", "hermes", "deepseek_harness", "dsh_superagent"}:
        return f"{root}/v1"
    return cleaned


def byok_account_compatible_with_engine(
    account: Mapping[str, Any], engine_kind: str | None
) -> bool:
    """Return True when a direct BYOK account (no LiteLLM gateway) matches ``engine_kind``."""
    kind = str(engine_kind or "").strip().lower()
    if not kind:
        return True
    slug = str(account.get("provider_type") or "").strip().lower()
    base = str(account.get("base_url") or "").strip().lower()
    is_anthropic = slug == "anthropic" or "/anthropic" in base
    if kind == "claude_code":
        return is_anthropic
    if kind == "codex":
        return slug == "openai"
    # pi / hermes / assistant speak OpenAI Chat Completions.
    return not is_anthropic


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_byok_base_url(raw_url: str, *, allow_private: bool | None = None) -> str:
    """Validate and normalize a user-supplied upstream API base URL with SSRF guards."""
    cleaned = str(raw_url or "").strip()
    if not cleaned:
        raise _invalid("base_url must not be empty")
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise _invalid("base_url must use https:// or http://")
    if parsed.username is not None or parsed.password is not None:
        raise _invalid("base_url must not contain embedded credentials")
    if parsed.query or parsed.fragment:
        raise _invalid("base_url must not contain query parameters or fragments")
    host = str(parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise _invalid("base_url must include a hostname")
    try:
        port = parsed.port
    except ValueError as exc:
        raise _invalid("base_url has an invalid port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise _invalid("base_url port must be between 1 and 65535")

    permit_private = _allow_private_urls() if allow_private is None else bool(allow_private)
    if not permit_private:
        if host in _DISALLOWED_HOSTNAMES or host.endswith(_DISALLOWED_HOST_SUFFIXES):
            raise _invalid(
                f"base_url host {host!r} is not allowed; private, loopback, and metadata addresses are blocked"
            )
        try:
            literal_ip = ipaddress.ip_address(host)
        except ValueError:
            literal_ip = None
        if literal_ip is not None:
            if _is_disallowed_ip(literal_ip):
                raise _invalid(
                    f"base_url address {host!r} is not allowed; private, loopback, link-local, and metadata IPs are blocked"
                )
        else:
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
                        f"base_url host {host!r} resolves to a disallowed private, loopback, link-local, or metadata IP"
                    )

    return cleaned.rstrip("/")


def resolve_effective_base_url(provider_type: str, base_url: str | None) -> str:
    """Resolve explicit base_url or preset default, enforcing SSRF validation when present."""
    raw = str(base_url or "").strip()
    if raw:
        return validate_byok_base_url(raw)
    preset = BYOK_PROVIDER_PRESETS.get(provider_type)
    if preset is not None and preset.base_url:
        return preset.base_url.rstrip("/")
    return ""


def litellm_byok_server_config() -> tuple[str, str] | None:
    """Return ``(server_base_url, master_key)`` when gateway routing is explicitly configured."""
    base_url = str(os.environ.get("ASTRABOX_LITELLM_SERVER_BASE_URL") or "").strip().rstrip("/")
    master_key = str(os.environ.get("LITELLM_MASTER_KEY") or "").strip()
    if not base_url or not master_key:
        return None
    return base_url, master_key


def litellm_byok_sandbox_base_url(server_base_url: str) -> str:
    """Return the sandbox-reachable URL for the configured gateway."""
    external = str(os.environ.get("ASTRABOX_LITELLM_BASE_URL") or "").strip().rstrip("/")
    if external:
        return external
    return server_base_url.rstrip("/")


def litellm_upstream_model(provider_type: str, model_id: str) -> str:
    preset = BYOK_PROVIDER_PRESETS.get(provider_type)
    litellm_provider = preset.effective_litellm_provider if preset is not None else provider_type
    if model_id.startswith(f"{litellm_provider}/"):
        return model_id
    return f"{litellm_provider}/{model_id}"


def byok_gateway_alias(account_id: str, model_id: str) -> str:
    return f"byok/{account_id}/{model_id}"


def encode_model_ids(models: Sequence[str]) -> str | None:
    cleaned = [str(item).strip() for item in models if str(item).strip()]
    return json.dumps(cleaned, separators=(",", ":")) if cleaned else None


def decode_model_ids(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if isinstance(item, str) and str(item).strip()]


def encode_gateway_meta(meta: Mapping[str, Any] | None) -> str | None:
    if not meta:
        return None
    return json.dumps(dict(meta), separators=(",", ":"))


def decode_gateway_meta(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return dict(parsed) if isinstance(parsed, dict) else None


def _extract_error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, Mapping):
        err = payload.get("error")
        if isinstance(err, Mapping):
            detail = str(err.get("message") or err.get("type") or err.get("code") or "").strip()
            if detail:
                return detail
        elif isinstance(err, str) and err.strip():
            return err.strip()
        msg = str(payload.get("message") or payload.get("detail") or "").strip()
        if msg:
            return msg
    return f"HTTP {response.status_code}"


def _parse_models_payload(payload: Any) -> list[dict[str, str]]:
    if not isinstance(payload, Mapping):
        return []
    entries = payload.get("data")
    if not isinstance(entries, list):
        entries = payload.get("models")
    if not isinstance(entries, list):
        return []
    models: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        model_id = str(entry.get("id") or entry.get("slug") or entry.get("name") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        display_name = str(entry.get("display_name") or "").strip() or model_id
        models.append({"id": model_id, "display_name": display_name})
        if len(models) >= MAX_BYOK_MODELS:
            break
    return models


async def verify_and_discover_byok_models(
    *,
    provider_type: str,
    api_key: str,
    base_url: str,
    explicit_models: Sequence[str] = (),
    account_label: str,
    timeout_s: float = _HTTP_TIMEOUT_S,
) -> list[dict[str, str]]:
    """Verify an API key against ``GET <base_url>/models`` and return discovered models.

    Raises ``MODEL_ACCOUNT_API_KEY_REJECTED`` (401/403) when upstream refuses the key.
    When upstream lacks a ``/models`` endpoint (404/405/501) and ``explicit_models``
    were supplied, accepts cleanly and returns those models.
    """
    explicit = [{"id": m, "display_name": m} for m in explicit_models]
    if not base_url:
        if explicit:
            return explicit
        raise _invalid(
            f"provider {provider_type!r} requires base_url or at least one explicit model id"
        )

    models_url = f"{base_url.rstrip('/')}/models"
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    try:
        async with asyncio.timeout(timeout_s):
            async with managed_async_client(
                httpx_module=httpx,
                name="byok_discovery",
                timeout=timeout_s,
                follow_redirects=False,
            ) as client:
                response = await client.get(models_url, headers=headers, timeout=timeout_s)
    except (httpx.HTTPError, TimeoutError) as exc:
        raise _models_unavailable(
            account_label,
            f"{provider_display_name(provider_type)} model list could not be reached ({type(exc).__name__})",
        ) from exc

    if response.status_code in (401, 403):
        raise _api_key_rejected(
            f"{provider_display_name(provider_type)} refused the API key ({_extract_error_message(response)})",
            status_code=response.status_code,
        )

    if response.status_code in (404, 405, 501):
        if explicit:
            return explicit
        raise _models_unavailable(
            account_label,
            f"{provider_display_name(provider_type)} does not expose a /models endpoint (HTTP {response.status_code}); "
            "specify at least one model ID explicitly",
            retryable=False,
        )

    if response.status_code != 200:
        raise _models_unavailable(
            account_label,
            f"{provider_display_name(provider_type)} model list answered {response.status_code} "
            f"({_extract_error_message(response)})",
            retryable=response.status_code >= 500 or response.status_code == 429,
        )

    try:
        payload = response.json()
    except ValueError:
        payload = None
    discovered = _parse_models_payload(payload)
    if explicit:
        return explicit
    if discovered:
        return discovered
    preset = BYOK_PROVIDER_PRESETS.get(provider_type)
    if preset is not None and preset.default_models:
        return [{"id": m, "display_name": m} for m in preset.default_models]
    return []


async def register_byok_gateway_routes(
    *,
    account_id: str,
    owner_user_id: str,
    provider_type: str,
    api_key: str,
    base_url: str,
    model_ids: Sequence[str],
) -> tuple[dict[str, Any], str] | None:
    """Register isolated routes and a scoped virtual key on the configured LiteLLM proxy.

    Returns ``(gateway_meta, virtual_key)`` when the proxy is configured, or ``None``
    when operating in direct fallback mode. Rolls back partial ``/model/new`` entries
    on failure so no orphan routes are left behind.
    """
    config = litellm_byok_server_config()
    if config is None:
        return None
    gateway_base, master_key = config
    route_models = list(dict.fromkeys(str(m).strip() for m in model_ids if str(m).strip()))[
        :MAX_BYOK_GATEWAY_MODELS
    ]
    if not route_models:
        return None

    headers = {
        "Authorization": f"Bearer {master_key}",
        "Content-Type": "application/json",
    }
    created_entries: list[dict[str, str]] = []
    aliases: list[str] = []

    async with managed_async_client(
        httpx_module=httpx,
        name="litellm_byok",
        timeout=_HTTP_TIMEOUT_S,
        follow_redirects=False,
    ) as client:
        try:
            for model_id in route_models:
                alias = byok_gateway_alias(account_id, model_id)
                upstream_model = litellm_upstream_model(provider_type, model_id)
                litellm_params: dict[str, Any] = {
                    "model": upstream_model,
                    "api_key": api_key,
                }
                if base_url:
                    litellm_params["api_base"] = base_url
                body = {
                    "model_name": alias,
                    "litellm_params": litellm_params,
                    "model_info": {
                        "astrabox_byok_account_id": account_id,
                        "astrabox_owner_user_id": owner_user_id,
                    },
                }
                resp = await client.post(
                    f"{gateway_base}/model/new",
                    json=body,
                    headers=headers,
                    timeout=_HTTP_TIMEOUT_S,
                )
                if resp.status_code not in (200, 201):
                    raise APIError(
                        code="MODEL_GATEWAY_REGISTRATION_FAILED",
                        message=(
                            f"failed to register model route for {model_id!r} "
                            f"(HTTP {resp.status_code})"
                        ),
                        status_code=502,
                        retryable=resp.status_code >= 500,
                    )
                try:
                    data = resp.json()
                except ValueError:
                    data = {}
                model_info = data.get("model_info") if isinstance(data, Mapping) else None
                entry_id = str(
                    (data.get("model_id") if isinstance(data, Mapping) else None)
                    or (model_info.get("id") if isinstance(model_info, Mapping) else None)
                    or ""
                ).strip()
                entry: dict[str, str] = {
                    "alias": alias,
                    "model": model_id,
                    "upstream_model": upstream_model,
                }
                if entry_id:
                    entry["id"] = entry_id
                created_entries.append(entry)
                aliases.append(alias)

            key_alias = f"astrabox-byok-{account_id}"
            key_resp = await client.post(
                f"{gateway_base}/key/generate",
                json={
                    "key_alias": key_alias,
                    "key_type": SANDBOX_INFERENCE_KEY_TYPE,
                    "models": aliases,
                    "metadata": {
                        "astrabox_byok_account_id": account_id,
                        "astrabox_user_id": owner_user_id,
                    },
                },
                headers=headers,
                timeout=_HTTP_TIMEOUT_S,
            )
            if key_resp.status_code not in (200, 201):
                raise APIError(
                    code="MODEL_GATEWAY_KEY_FAILED",
                    message=f"failed to create scoped model key (HTTP {key_resp.status_code})",
                    status_code=502,
                    retryable=key_resp.status_code >= 500,
                )
            try:
                key_data = key_resp.json()
            except ValueError:
                key_data = {}
            virtual_key = str(
                key_data.get("key") if isinstance(key_data, Mapping) else ""
            ).strip()
            if not virtual_key:
                raise APIError(
                    code="MODEL_GATEWAY_KEY_FAILED",
                    message="gateway returned no scoped model key",
                    status_code=502,
                )
            virtual_key_id = str(
                (key_data.get("token") if isinstance(key_data, Mapping) else None)
                or (key_data.get("key_name") if isinstance(key_data, Mapping) else None)
                or ""
            ).strip()
            meta: dict[str, Any] = {
                "gateway_base_url": gateway_base,
                "key_alias": key_alias,
                "model_entries": created_entries,
            }
            if virtual_key_id:
                meta["virtual_key_id"] = virtual_key_id
            return meta, virtual_key
        except BaseException:
            await _delete_model_entries(
                client,
                gateway_base=gateway_base,
                headers=headers,
                entries=created_entries,
            )
            raise


async def _delete_model_entries(
    client: httpx.AsyncClient,
    *,
    gateway_base: str,
    headers: Mapping[str, str],
    entries: Sequence[Mapping[str, Any]],
) -> None:
    for entry in entries:
        entry_id = str(entry.get("id") or "").strip()
        if not entry_id:
            continue
        try:
            resp = await client.post(
                f"{gateway_base}/model/delete",
                json={"id": entry_id},
                headers=dict(headers),
                timeout=_HTTP_TIMEOUT_S,
            )
            if resp.status_code not in (200, 204, 404):
                logger.warning(
                    "byok gateway model delete refused: id=%s status=%s",
                    entry_id,
                    resp.status_code,
                )
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup
            logger.warning(
                "byok gateway model delete failed: id=%s error=%s",
                entry_id,
                type(exc).__name__,
            )


async def cleanup_byok_gateway_routes(
    *,
    gateway_meta: Mapping[str, Any] | None,
    virtual_key: str | None = None,
) -> None:
    """Best-effort removal of LiteLLM model entries and revocation of the scoped virtual key."""
    if not gateway_meta:
        return
    config = litellm_byok_server_config()
    if config is None:
        return
    gateway_base, master_key = config
    headers = {
        "Authorization": f"Bearer {master_key}",
        "Content-Type": "application/json",
    }
    entries = gateway_meta.get("model_entries")
    key_refs: list[str] = []
    if virtual_key and str(virtual_key).strip():
        key_refs.append(str(virtual_key).strip())
    else:
        for field_name in ("virtual_key_id", "key_alias"):
            val = str(gateway_meta.get(field_name) or "").strip()
            if val:
                key_refs.append(val)
                break

    async with managed_async_client(
        httpx_module=httpx,
        name="litellm_byok",
        timeout=_HTTP_TIMEOUT_S,
        follow_redirects=False,
    ) as client:
        if isinstance(entries, list):
            await _delete_model_entries(
                client,
                gateway_base=gateway_base,
                headers=headers,
                entries=[e for e in entries if isinstance(e, Mapping)],
            )
        if key_refs:
            try:
                resp = await client.post(
                    f"{gateway_base}/key/delete",
                    json={"keys": key_refs},
                    headers=headers,
                    timeout=_HTTP_TIMEOUT_S,
                )
                if resp.status_code not in (200, 204, 404):
                    logger.warning(
                        "byok gateway key delete refused: status=%s",
                        resp.status_code,
                    )
            except Exception as exc:  # noqa: BLE001 - best-effort cleanup
                logger.warning(
                    "byok gateway key delete failed: error=%s",
                    type(exc).__name__,
                )


__all__ = [
    "ALLOW_PRIVATE_URLS_ENV",
    "BYOK_PROVIDER_PRESETS",
    "ByokProviderPreset",
    "GATEWAY_VIRTUAL_KEY_SECRET",
    "MAX_BYOK_GATEWAY_MODELS",
    "MAX_BYOK_MODELS",
    "PROVIDER_SLUG_PATTERN",
    "VENDOR_BYOK_API_KEY",
    "byok_account_compatible_with_engine",
    "byok_gateway_alias",
    "byok_gateway_base_url_for_engine",
    "cleanup_byok_gateway_routes",
    "decode_gateway_meta",
    "decode_model_ids",
    "encode_gateway_meta",
    "encode_model_ids",
    "litellm_byok_sandbox_base_url",
    "litellm_byok_server_config",
    "litellm_upstream_model",
    "model_endpoint_key",
    "normalize_model_ids",
    "normalize_provider_type",
    "parse_byok_model_ref",
    "provider_display_name",
    "register_byok_gateway_routes",
    "resolve_effective_base_url",
    "validate_byok_base_url",
    "verify_and_discover_byok_models",
]
