"""Unit tests for LiteLLMModelEndpointProvider.list_models() filtering & allowlist."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from astrabox.providers.model import (
    LiteLLMModelEndpointProvider,
    MODELS_CATALOG_JSON_ENV,
    MODELS_DEFAULT_ID_ENV,
)


def _mock_response(url: str, status_code: int, payload: Any) -> httpx.Response:
    return httpx.Response(
        status_code,
        json=payload,
        request=httpx.Request("GET", url),
    )


def _model_info_item(
    model_name: str,
    *,
    db_model: bool = False,
    api_key: Any = None,
) -> dict[str, Any]:
    return {
        "model_name": model_name,
        "model_info": {"db_model": db_model},
        "litellm_params": {"api_key": api_key},
    }


def _patch_env(monkeypatch: pytest.MonkeyPatch, catalog: str | None = None, default_id: str | None = None) -> None:
    monkeypatch.setenv("ASTRABOX_LITELLM_SERVER_BASE_URL", "http://gateway.local:4000")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test-master")
    if catalog is None:
        monkeypatch.delenv(MODELS_CATALOG_JSON_ENV, raising=False)
    else:
        monkeypatch.setenv(MODELS_CATALOG_JSON_ENV, catalog)
    if default_id is None:
        monkeypatch.delenv(MODELS_DEFAULT_ID_ENV, raising=False)
    else:
        monkeypatch.setenv(MODELS_DEFAULT_ID_ENV, default_id)


def test_list_models_filters_byok_db_wildcards_unresolved_and_brands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_env(monkeypatch)
    seen_urls: list[str] = []

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        seen_urls.append(url)
        assert headers == {"Authorization": "Bearer sk-test-master"}
        assert timeout == 5.0
        assert url.endswith("/model/info")
        return _mock_response(
            url,
            200,
            {
                "data": [
                    _model_info_item("glm-5.4", api_key=None),
                    _model_info_item("claude-sonnet-5", api_key="sk-live-key"),
                    _model_info_item("byok/mact_other/deepseek-flash", db_model=True),
                    _model_info_item("BYOK/mact_upper/gpt-5", db_model=False),
                    _model_info_item("tenant-db-route", db_model=True, api_key="sk-db"),
                    _model_info_item("openai/*", api_key="sk-wild"),
                    _model_info_item("anthropic/*", api_key=None),
                    _model_info_item("unconfigured-gpt", api_key="os.environ/OPENAI_API_KEY"),
                    _model_info_item("unconfigured-mixed", api_key="OS.ENVIRON/KEY"),
                    _model_info_item("proxy-litellm-route", api_key="sk-ok"),
                    _model_info_item("casdoor-internal", api_key="sk-ok"),
                    _model_info_item("autumn-meter", api_key="sk-ok"),
                    _model_info_item("vercel-ai-route", api_key="sk-ok"),
                    _model_info_item("wafer-test", api_key="sk-ok"),
                    _model_info_item("ccode-proxy", api_key="sk-ok"),
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    provider = LiteLLMModelEndpointProvider()
    assert provider.list_models() == ["claude-sonnet-5", "glm-5.4"]
    assert seen_urls == ["http://gateway.local:4000/model/info"]


def test_list_models_allowlist_intersection_order_and_env_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = json.dumps(
        [
            {"id": "kimi-k3.1-pro"},
            {"id": "glm-5.4"},
            {"id": "deepseek-v4.1-flash"},
            {"id": "not-on-gateway"},
            {"id": "glm-5.3"},
            {"id": "byok/mact_evil/secret"},
            {"id": "openai/*"},
            {"id": "vercel-bad"},
        ]
    )
    _patch_env(monkeypatch, catalog=catalog, default_id="glm-5.4")

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        return _mock_response(
            url,
            200,
            {
                "data": [
                    _model_info_item("ergo-1.0", api_key=None),
                    _model_info_item("glm-5.3", api_key="os.environ/VERCEL_AI_GATEWAY_API_KEY"),
                    _model_info_item("deepseek-v4.1-flash", api_key=None),
                    _model_info_item("glm-5.4", api_key=None),
                    _model_info_item("kimi-k3.1-pro", api_key=None),
                    _model_info_item("byok/mact_evil/secret", db_model=True),
                    _model_info_item("openai/*", api_key=None),
                    _model_info_item("vercel-bad", api_key=None),
                    _model_info_item("unlisted-gateway-model", api_key="sk-ok"),
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    provider = LiteLLMModelEndpointProvider()
    assert provider.list_models() == [
        "glm-5.4",
        "kimi-k3.1-pro",
        "deepseek-v4.1-flash",
        "glm-5.3",
    ]


def test_list_models_allowlist_uses_is_default_when_env_default_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = json.dumps(
        [
            {"id": "kimi-k3"},
            {"id": "ergo-1.0", "is_default": True},
            {"id": "glm-5.3-flash"},
        ]
    )
    _patch_env(monkeypatch, catalog=catalog, default_id=None)

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        return _mock_response(
            url,
            200,
            {
                "data": [
                    _model_info_item("glm-5.3-flash", api_key=None),
                    _model_info_item("ergo-1.0", api_key=None),
                    _model_info_item("kimi-k3", api_key=None),
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    provider = LiteLLMModelEndpointProvider()
    assert provider.list_models() == ["ergo-1.0", "kimi-k3", "glm-5.3-flash"]


def test_list_models_allowlist_empty_intersection_does_not_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_env(monkeypatch, catalog='[{"id":"only-missing"}]', default_id="only-missing")

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        return _mock_response(
            url,
            200,
            {"data": [_model_info_item("other-model", api_key=None)]},
        )

    monkeypatch.setattr(httpx, "get", fake_get)
    assert LiteLLMModelEndpointProvider().list_models() == []


@pytest.mark.parametrize("bad_catalog", ["not-json", "{}", "[]", '[{"foo":"bar"}]'])
def test_list_models_invalid_or_empty_allowlist_falls_back_safely(
    monkeypatch: pytest.MonkeyPatch,
    bad_catalog: str,
) -> None:
    _patch_env(monkeypatch, catalog=bad_catalog)

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        return _mock_response(
            url,
            200,
            {
                "data": [
                    _model_info_item("glm-5.4", api_key=None),
                    _model_info_item("byok/mact_other/secret", db_model=True),
                    _model_info_item("db-only", db_model=True),
                    _model_info_item("openai/*"),
                    _model_info_item("missing-key", api_key="os.environ/MISSING"),
                    _model_info_item("litellm-internal"),
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", fake_get)
    assert LiteLLMModelEndpointProvider().list_models() == ["glm-5.4"]


@pytest.mark.parametrize("status_code", [404, 405])
def test_list_models_falls_back_to_v1_models_only_on_404_or_405(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    _patch_env(monkeypatch)
    seen_urls: list[str] = []

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        seen_urls.append(url)
        if url.endswith("/model/info"):
            return _mock_response(url, status_code, {"detail": "not supported"})
        return _mock_response(
            url,
            200,
            {
                "data": [
                    {"id": "gpt-5"},
                    {"id": "claude-sonnet-5"},
                    {"id": "byok/mact_other/deepseek-flash"},
                    {"id": "BYOK/mact_other/deepseek-v4-pro"},
                    {"id": "openai/*"},
                    {"id": "wafer-internal"},
                    {"id": "db-flagged", "model_info": {"db_model": True}},
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    assert LiteLLMModelEndpointProvider().list_models() == ["claude-sonnet-5", "gpt-5"]
    assert seen_urls == [
        "http://gateway.local:4000/model/info",
        "http://gateway.local:4000/v1/models",
    ]


@pytest.mark.parametrize("status_code", [401, 403, 500, 502])
def test_list_models_does_not_fall_back_on_non_404_405_errors(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    _patch_env(monkeypatch)
    seen_urls: list[str] = []

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        seen_urls.append(url)
        return _mock_response(url, status_code, {"error": "boom"})

    monkeypatch.setattr(httpx, "get", fake_get)

    assert LiteLLMModelEndpointProvider().list_models() == []
    assert seen_urls == ["http://gateway.local:4000/model/info"]
