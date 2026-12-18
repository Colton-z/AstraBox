"""Editable Deployment configuration schema.

Describes the trigger scenes, webhook signature parameters, execution
identities, attention policies, and fields accepted by the Deployment create
and update endpoints. Used both by ``GET /api/v1/admin/deployment-schema`` and
client-side by the CLI when speaking to an older server without that route.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from astrabox.common.utils.webhook_signature import signature_window_seconds
from astrabox.core.service.orchestrator.channel_context import (
    CHANNEL_PROMPT_VARIABLES,
    DEFAULT_CHANNEL_PROMPT_TEMPLATE,
    MAX_CHANNEL_PROMPT_CHARS,
)
from astrabox.seams.channel import EXECUTION_MODES

DEPLOYMENT_SCHEMA_VERSION = 1

_ATTENTION_POLICIES = ["all", "mentions", "participated", "proactive", "agent_decided"]

DEPLOYMENT_GROUPS: list[dict[str, str]] = [
    {"id": "identity"},
    {"id": "trigger"},
    {"id": "channel"},
    {"id": "execution"},
]

DEPLOYMENT_FIELD_SCHEMA: list[dict[str, Any]] = [
    {"key": "scene", "type": "string", "group": "identity", "required": True},
    {"key": "name", "type": "string", "group": "identity"},
    {"key": "enabled", "type": "boolean", "group": "identity", "default": True},
    {"key": "prompt_prefix", "type": "text", "group": "trigger", "default": ""},
    {"key": "secret", "type": "string", "group": "trigger"},
    {"key": "schedule", "type": "object", "group": "trigger"},
    {"key": "channel_config", "type": "object", "group": "channel"},
    {"key": "credentials", "type": "object", "group": "channel"},
    {
        "key": "attention_policy",
        "type": "enum",
        "group": "channel",
        "enum": list(_ATTENTION_POLICIES),
    },
    {"key": "response_instruction", "type": "text", "group": "channel"},
    {
        "key": "channel_prompt_template",
        "type": "text",
        "group": "channel",
        "default": DEFAULT_CHANNEL_PROMPT_TEMPLATE,
        "variables": list(CHANNEL_PROMPT_VARIABLES),
        "max_length": MAX_CHANNEL_PROMPT_CHARS,
    },
    {"key": "allowed_participants", "type": "string_list", "group": "channel"},
    {
        "key": "execution_mode",
        "type": "enum",
        "group": "execution",
        "enum": list(EXECUTION_MODES),
        "default": EXECUTION_MODES[0],
    },
    {"key": "execution_user_id", "type": "string", "group": "execution"},
]


def get_deployment_schema(
    channel_providers: Sequence[Mapping[str, Any]] = (),
    *,
    hmac_window_seconds: int | None = None,
) -> dict[str, Any]:
    """Return the Deployment form and trigger schema for CLI and admin clients."""
    window = (
        signature_window_seconds()
        if hmac_window_seconds is None
        else int(hmac_window_seconds)
    )
    providers = [dict(item) for item in channel_providers]
    scenes: list[dict[str, Any]] = [
        {
            "scene": "hmac",
            "kind": "webhook",
            "uses_trigger_secret": True,
            "supports_name": True,
            "supports_schedule": False,
            "auth_headers": ["X-Webhook-Timestamp", "X-Webhook-Signature"],
        },
        {
            "scene": "scheduler",
            "kind": "webhook",
            "uses_trigger_secret": True,
            "supports_name": True,
            "supports_schedule": False,
            "auth_headers": ["X-Webhook-Secret", "Authorization"],
        },
        {
            "scene": "schedule",
            "kind": "schedule",
            "uses_trigger_secret": False,
            "supports_name": True,
            "supports_schedule": True,
            "auth_headers": [],
        },
    ]
    for provider in providers:
        channel_name = str(provider.get("channel") or "").strip()
        scene_name = str(provider.get("scene") or (f"channel:{channel_name}" if channel_name else "")).strip()
        if not scene_name:
            continue
        scenes.append(
            {
                "scene": scene_name,
                "kind": "channel",
                "channel": channel_name,
                "uses_trigger_secret": bool(provider.get("uses_trigger_secret")),
                "supports_name": True,
                "supports_schedule": False,
                "supports_source": bool(provider.get("supports_source")),
                "can_configure_execution_user": bool(
                    provider.get("can_configure_execution_user")
                ),
                "execution_modes": list(provider.get("execution_modes") or []),
                "config_fields": list(provider.get("config_fields") or []),
                "credential_fields": list(provider.get("credential_fields") or []),
                "callback_path": provider.get("callback_path"),
            }
        )
    return {
        "version": DEPLOYMENT_SCHEMA_VERSION,
        "groups": [dict(group) for group in DEPLOYMENT_GROUPS],
        "fields": [dict(field) for field in DEPLOYMENT_FIELD_SCHEMA],
        "scenes": scenes,
        "execution_modes": list(EXECUTION_MODES),
        "attention_policies": list(_ATTENTION_POLICIES),
        "webhook_signature": {
            "header_timestamp": "X-Webhook-Timestamp",
            "header_signature": "X-Webhook-Signature",
            "algorithm": "Base64(HMAC-SHA256(secret, '<timestamp>.<sha256_hex(body)>'))",
            "window_seconds": window,
        },
        "channel_providers": providers,
    }


__all__ = [
    "DEPLOYMENT_FIELD_SCHEMA",
    "DEPLOYMENT_GROUPS",
    "DEPLOYMENT_SCHEMA_VERSION",
    "get_deployment_schema",
]
