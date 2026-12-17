"""Metadata for the SDK-owned protocol routes outside FastAPI's route parser."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from astrabox.api.documentation import object_schema, request_body

A2A_SPEC = "https://a2a-protocol.org/v1.0.1/specification/"


def _component(title: str) -> str:
    return "A2A" + re.sub(r"[^a-zA-Z0-9]", "", title)


@lru_cache(maxsize=1)
def a2a_components() -> dict[str, Any]:
    """Rebase references in the official schema bundle, preserving native fields."""
    bundle = json.loads((Path(__file__).parent / "schemas" / "a2a.json").read_text())
    names = {
        re.sub(r"[^a-z0-9]", "", title.lower()): _component(title)
        for title in bundle["definitions"]
    }

    def rebase(value: Any) -> Any:
        if isinstance(value, list):
            return [rebase(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {key: rebase(item) for key, item in value.items()}
        if "$ref" in result:
            name = result["$ref"].removesuffix(".jsonschema.json").rsplit(".", 1)[-1].lower()
            result["$ref"] = "#/components/schemas/" + names[name]
        return result

    return {_component(title): rebase(value) for title, value in bundle["definitions"].items()}


def a2a_operation(*, card: bool, assistant: bool) -> dict[str, Any]:
    """Describe a native card or JSON-RPC endpoint, independent of its mount path."""
    common: dict[str, Any] = {
        "tags": ["A2A"],
        "externalDocs": {"url": A2A_SPEC},
        "description": "A2A 1.0.1 (wire version 1.0), implemented by a2a-sdk 1.4.1. Native protobuf JSON fields and error codes apply. Check the Agent Card for optional capabilities. "
        + (
            "Requires the workspace-and-target-bound Assistant capability bearer."
            if assistant
            else "Requires an identity allowed to use the target Agent."
        ),
    }
    if assistant:
        common["security"] = [{"BearerAuth": []}]
    if card:
        return {
            **common,
            "summary": "Discover Agent card",
            "responses": {
                "default": {
                    "description": "Authentication/authorization rejection or native protocol error.",
                    "content": {
                        "application/json": {
                            "schema": {"type": "object", "additionalProperties": True}
                        }
                    },
                },
                "200": {
                    "description": "Native AgentCard; capability fields describe what this Agent supports.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/A2AAgentCard"}
                        }
                    },
                },
            },
        }
    from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher

    # The SDK owns the method names and parameter messages.
    names = {key.removeprefix("A2A").lower(): key for key in a2a_components()}
    methods = {
        method: names[cast(Any, model).DESCRIPTOR.name.lower()]
        for method, model in JsonRpcDispatcher.METHOD_TO_MODEL.items()
    }
    variants = [
        {
            "title": method,
            **object_schema(
                {
                    "jsonrpc": {"const": "2.0"},
                    "id": {"type": ["string", "integer"]},
                    "method": {"const": method},
                    "params": {"$ref": "#/components/schemas/" + title},
                },
                required=("jsonrpc", "id", "method", "params"),
            ),
        }
        for method, title in methods.items()
    ]
    results = [
        "Send Message Response", "Task", "List Tasks Response", "Agent Card",
        "Task Push Notification Config", "List Task Push Notification Configs Response",
    ]
    response = object_schema(
        {
            "jsonrpc": {"const": "2.0"},
            "id": {"type": ["string", "integer", "null"]},
            "result": {
                "anyOf": [
                    {"$ref": "#/components/schemas/" + _component(title)} for title in results
                ] + [{"type": "null"}]
            },
            "error": object_schema(
                {"code": {"type": "integer"}, "message": {"type": "string"}, "data": {}},
                required=("code", "message"),
            ),
        },
        required=("jsonrpc", "id"),
    )
    return {
        **common,
        "summary": "Call Agent through A2A",
        **request_body({"oneOf": variants}),
        "parameters": [
            {
                "name": "A2A-Version",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "enum": ["1.0"]},
            }
        ],
        "responses": {
            "default": {
                "description": "Native JSON-RPC error or platform authentication/authorization rejection.",
                "content": {
                    "application/json": {
                        "schema": {
                            "anyOf": [response, {"$ref": "#/components/schemas/ErrorResponse"}]
                        }
                    }
                },
            },
            "200": {
                "description": "JSON-RPC result/error, or SSE StreamResponse events for streaming methods.",
                "content": {
                    "application/json": {"schema": response},
                    "text/event-stream": {
                        "schema": {
                            "type": "string",
                            "description": "SSE data contains native JSON-RPC StreamResponse results.",
                        }
                    },
                },
            },
        },
    }


# The SDK route names define the 1.0 HTTP binding. Parameter names and types
# below are read from the very same protobuf schemas as the JSON-RPC binding.
_REST: dict[str, tuple[str, str, str]] = {
    "on_message_send": ("SendMessage", "SendMessageRequest", "SendMessageResponse"),
    "on_message_send_stream": ("SendStreamingMessage", "SendMessageRequest", "StreamResponse"),
    "on_cancel_task": ("CancelTask", "CancelTaskRequest", "Task"),
    "on_subscribe_to_task": ("SubscribeToTask", "", "StreamResponse"),
    "on_get_task": ("GetTask", "GetTaskRequest", "Task"),
    "list_tasks": ("ListTasks", "ListTasksRequest", "ListTasksResponse"),
    "get_push_notification": ("GetTaskPushNotificationConfig", "", "TaskPushNotificationConfig"),
    "delete_push_notification": ("DeleteTaskPushNotificationConfig", "", ""),
    "set_push_notification": (
        "CreateTaskPushNotificationConfig", "TaskPushNotificationConfig", "TaskPushNotificationConfig",
    ),
    "list_push_notifications": (
        "ListTaskPushNotificationConfigs", "ListTaskPushNotificationConfigsRequest",
        "ListTaskPushNotificationConfigsResponse",
    ),
    "handle_authenticated_agent_card": ("GetExtendedAgentCard", "", "AgentCard"),
}


def a2a_rest_operation(route_name: str, *, assistant: bool) -> dict[str, Any]:
    method, request, response = _REST[route_name]
    media = "application/a2a+json"
    parameters: list[dict[str, Any]] = [
        {"name": "A2A-Version", "in": "header", "required": True, "schema": {"type": "string", "enum": ["1.0"]}},
        {"name": "A2A-Extensions", "in": "header", "schema": {"type": "string"}},
    ]
    success: dict[str, Any] = {media: {
        "schema": {"$ref": "#/components/schemas/A2A" + response} if response else {"type": "object"},
    }}
    if response == "StreamResponse":
        success = {"text/event-stream": {
            "schema": {"type": "string", "description": "SSE carrying native StreamResponse events."},
        }}
    operation: dict[str, Any] = {
        "summary": method + " (HTTP+JSON)",
        "description": "A2A 1.0.1 over HTTP+JSON. Use the target's advertised capabilities.",
        "tags": ["A2A"], "parameters": parameters, "externalDocs": {"url": A2A_SPEC},
        "responses": {
            "200": {"description": method + " result", "content": success},
            "default": {"description": "A2A error or authentication/authorization failure."},
        },
    }
    if assistant:
        operation["security"] = [{"BearerAuth": []}]
    if request:
        if route_name in {"on_get_task", "list_tasks", "list_push_notifications"}:
            for key, schema in a2a_components()["A2A" + request]["properties"].items():
                if key not in {"tenant", "id", "taskId"}:
                    parameters.append({"name": key, "in": "query", "schema": schema})
        else:
            operation["requestBody"] = {
                "required": route_name != "on_cancel_task",
                "content": {media: {"schema": {"$ref": "#/components/schemas/A2A" + request}}},
            }
    return operation


SATORI_SPEC = "https://satori.chat/en-US/protocol/api.html"
_SATORI_ERROR = {
    "description": "Refused or failed; the transport status is authoritative.",
    "content": {"application/json": {"schema": object_schema(
        {"code": {"type": "string"}, "message": {"type": "string"}, "data": {}},
        required=("code", "message"),
    )}},
}


def satori_operation(*, proxy: bool) -> dict[str, Any]:
    """Describe the fixed-Agent Satori v1 action or resource endpoint."""
    common: dict[str, Any] = {
        "tags": ["Satori"],
        "externalDocs": {"url": SATORI_SPEC},
        "description": (
            "Satori v1 for one fixed Agent; see the Satori Agent integration guide. Responses are "
            "Satori objects without the console API envelope. The deployment's identity provider "
            "verifies the delegated execution identity; reads need `astrabox:read` and writes "
            "`astrabox:write` where the provider supplies API scopes."
        ),
    }
    if proxy:
        return {
            **common,
            "summary": "Read a Satori resource",
            "description": common["description"] + " `url` is an `internal:` link this endpoint issued.",
            "responses": {
                "200": {"description": "The resource bytes with their media type.",
                        "content": {"*/*": {"schema": {"type": "string", "format": "binary"}}}},
                "default": _SATORI_ERROR,
            },
        }
    return {
        **common,
        "summary": "Call a Satori action",
        "description": common["description"] + (
            " `action` is a Satori method such as `message.create`, `channel.list` or "
            "`upload.create`, or `internal/astrabox.*` for an AstraBox extension. "
            "`upload.create` takes multipart/form-data, one file per part; every other action "
            "takes a JSON object."
        ),
        "parameters": [
            {"name": "Satori-Platform", "in": "header", "required": True,
             "schema": {"type": "string", "enum": ["astrabox"]}},
            {"name": "Satori-User-ID", "in": "header", "required": True,
             "description": "The endpoint's Agent id; it selects the Agent Login, not an employee.",
             "schema": {"type": "string"}},
            {"name": "Idempotency-Key", "in": "header", "required": False,
             "description": "1..128 characters; a retried write with the same key is applied once.",
             "schema": {"type": "string", "maxLength": 128}},
        ],
        "requestBody": {"required": True, "content": {
            "application/json": {"schema": {"type": "object", "additionalProperties": True}},
            "multipart/form-data": {"schema": {"type": "object", "additionalProperties": {
                "type": "string", "format": "binary"}}},
        }},
        "responses": {
            "200": {"description": "The Satori result object of the action.",
                    "content": {"application/json": {"schema": {}}}},
            "default": _SATORI_ERROR,
        },
    }


def mcp_components() -> dict[str, Any]:
    """Read protocol parameter/result schemas from the installed MCP SDK."""
    from mcp.types import (
        CallToolRequest,
        ClientNotification,
        InitializeRequest,
        ListToolsRequest,
        PingRequest,
        ServerResult,
    )
    from pydantic import TypeAdapter

    components: dict[str, Any] = {}
    for name, value in {
        "MCPClientCall": InitializeRequest
        | PingRequest
        | ListToolsRequest
        | CallToolRequest
        | ClientNotification,
        "MCPServerResult": ServerResult,
    }.items():
        schema = TypeAdapter(value).json_schema(ref_template="#/components/schemas/MCP{model}")
        for key, definition in schema.pop("$defs", {}).items():
            components["MCP" + key] = definition
        components[name] = schema
    return components
