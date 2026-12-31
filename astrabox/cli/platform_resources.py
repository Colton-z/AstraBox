"""Platform resource, identity, artifact, connector, sandbox, system, and raw API commands."""

from __future__ import annotations

import argparse
import json
import webbrowser
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from astrabox.cli.client import ApiClient, as_items, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.inputs import (
    add_pagination_flags,
    build_params,
    parse_json_object,
    parse_kv_pairs,
    read_bytes_source,
    read_json_object_source,
    read_secret_source,
    require_confirmation,
)
from astrabox.cli.output import EXIT_FAILED, EXIT_OK, EXIT_USAGE, FORMAT_JSON, CliError, emit

_RP_COLUMNS = ("name", "display_name", "enabled", "endpoint_provider", "engine_kind")
_ENV_COLUMNS = ("name", "display_name", "version", "description")
_MCP_SERVER_COLUMNS = ("name", "mcp_server_id", "transport", "url", "enabled")
_MCP_TOKEN_COLUMNS = ("name", "scope", "token_id", "expires_at", "created_at")
_API_KEY_COLUMNS = ("name", "key_prefix", "scopes", "key_id", "expires_at", "created_at")
_API_KEY_CREATE_COLUMNS = ("name", "secret", "scopes", "key_id", "expires_at", "created_at")
_CONNECTOR_COLUMNS = ("name", "connector_id", "status", "available", "configured", "published")
_ARTIFACT_COLUMNS = ("title", "artifact_id", "session_id", "assistant_id", "updated_at")
_SANDBOX_COLUMNS = ("sandbox_id", "status", "backend", "session_id", "created_at")


def register(subparsers: Any) -> None:
    """Register platform resource and operator CLI groups on the top-level parser."""
    common = connection_flags()
    _register_whoami(subparsers, common)
    _register_runtime_profile(subparsers, common)
    _register_environment(subparsers, common)
    _register_mcp_server(subparsers, common)
    _register_my_mcp_server(subparsers, common)
    _register_skill(subparsers, common)
    _register_plugin(subparsers, common)
    _register_mcp_token(subparsers, common)
    _register_api_key(subparsers, common)
    _register_connector(subparsers, common)
    _register_artifact(subparsers, common)
    _register_sandbox(subparsers, common)
    _register_system(subparsers, common)
    _register_api(subparsers, common)


def _client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token))


# ── whoami ───────────────────────────────────────────────────────────────────


def _register_whoami(subparsers: Any, common: argparse.ArgumentParser) -> None:
    who = subparsers.add_parser(
        "whoami",
        parents=[common],
        help="Show the authenticated user and auth session details.",
    )
    who.add_argument(
        "--session",
        action="store_true",
        help="Read /api/v1/auth/session instead of /api/v1/user/current.",
    )
    who.set_defaults(func=_cmd_whoami)


def _cmd_whoami(args: argparse.Namespace) -> int:
    path = "/api/v1/auth/session" if args.session else "/api/v1/user/current"
    with _client(args) as client:
        payload = client.get(path)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── runtime-profile ──────────────────────────────────────────────────────────


def _register_runtime_profile(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("runtime-profile", help="Manage RuntimeProfile presets (admin).")
    cmds = group.add_subparsers(dest="runtime_profile_command", required=True)

    cmds.add_parser("list", parents=[common], help="List RuntimeProfiles.").set_defaults(
        func=_cmd_rp_list
    )

    get_p = cmds.add_parser("get", parents=[common], help="Inspect one RuntimeProfile.")
    get_p.add_argument("name", help="RuntimeProfile name.")
    get_p.set_defaults(func=_cmd_rp_get)

    models_p = cmds.add_parser("models", parents=[common], help="List models for a RuntimeProfile.")
    models_p.add_argument("name", help="RuntimeProfile name.")
    models_p.set_defaults(func=_cmd_rp_models)

    put_p = cmds.add_parser("put", parents=[common], help="Create or update a RuntimeProfile.")
    put_p.add_argument("name", help="RuntimeProfile name.")
    put_p.add_argument(
        "--from-file",
        required=True,
        metavar="PATH",
        help="JSON payload file or - for stdin.",
    )
    put_p.set_defaults(func=_cmd_rp_put)

    del_p = cmds.add_parser("delete", parents=[common], help="Delete a RuntimeProfile.")
    del_p.add_argument("name", help="RuntimeProfile name.")
    del_p.add_argument("--yes", action="store_true", help="Confirm deletion.")
    del_p.set_defaults(func=_cmd_rp_delete)


def _cmd_rp_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/admin/runtime-profiles")
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_RP_COLUMNS)
    return EXIT_OK


def _cmd_rp_get(args: argparse.Namespace) -> int:
    with _client(args) as client:
        items = as_items(client.get("/api/v1/admin/runtime-profiles"))
    for item in items:
        if str(item.get("name") or "") == args.name:
            emit(item, output=args.output, table=[item], columns=_RP_COLUMNS)
            return EXIT_OK
    raise CliError(f"runtime profile {args.name!r} not found", exit_code=EXIT_FAILED)


def _cmd_rp_models(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/admin/runtime-profiles/{quote(args.name, safe='')}/models"
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_rp_put(args: argparse.Namespace) -> int:
    body = read_json_object_source(args.from_file, label="runtime-profile JSON")
    with _client(args) as client:
        payload = client.put(
            f"/api/v1/admin/runtime-profiles/{quote(args.name, safe='')}",
            json=body,
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_RP_COLUMNS)
    return EXIT_OK


def _cmd_rp_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete runtime profile {args.name!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/admin/runtime-profiles/{quote(args.name, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── environment ──────────────────────────────────────────────────────────────


def _register_environment(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("environment", help="Inspect or update AstraBox Environments.")
    cmds = group.add_subparsers(dest="environment_command", required=True)

    list_p = cmds.add_parser("list", parents=[common], help="List visible Environments.")
    list_p.add_argument("--admin", action="store_true", help="List via /api/v1/admin/environments.")
    list_p.set_defaults(func=_cmd_env_list)

    cmds.add_parser(
        "current", parents=[common], help="Show the active Environment for your user."
    ).set_defaults(func=_cmd_env_current)

    get_p = cmds.add_parser("get", parents=[common], help="Inspect one Environment (admin).")
    get_p.add_argument("name", help="Environment name.")
    get_p.set_defaults(func=_cmd_env_get)

    upd_p = cmds.add_parser("update", parents=[common], help="Update an Environment (admin).")
    upd_p.add_argument("name", help="Environment name.")
    upd_p.add_argument("--display-name", required=True, help="Display name.")
    upd_p.add_argument("--version", type=int, required=True, help="Optimistic concurrency version.")
    upd_p.add_argument("--description", help="Environment description.")
    upd_p.add_argument(
        "--member",
        action="append",
        dest="member_user_ids",
        default=None,
        metavar="USER_ID",
        help="Replace member user IDs (repeatable).",
    )
    upd_p.add_argument("--clear-members", action="store_true", help="Set member_user_ids to [].")
    upd_p.set_defaults(func=_cmd_env_update)


def _cmd_env_list(args: argparse.Namespace) -> int:
    path = "/api/v1/admin/environments" if args.admin else "/api/v1/environments"
    with _client(args) as client:
        payload = client.get(path)
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_ENV_COLUMNS)
    return EXIT_OK


def _cmd_env_current(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/environments/current")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_ENV_COLUMNS)
    return EXIT_OK


def _cmd_env_get(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/admin/environments/{quote(args.name, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_ENV_COLUMNS)
    return EXIT_OK


def _cmd_env_update(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {
        "display_name": args.display_name,
        "version": args.version,
    }
    if args.description is not None:
        body["description"] = args.description
    if args.clear_members:
        body["member_user_ids"] = []
    elif args.member_user_ids is not None:
        body["member_user_ids"] = list(args.member_user_ids)
    with _client(args) as client:
        payload = client.put(f"/api/v1/admin/environments/{quote(args.name, safe='')}", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_ENV_COLUMNS)
    return EXIT_OK


# ── mcp-server ───────────────────────────────────────────────────────────────


def _register_mcp_server(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("mcp-server", help="Manage global admin MCP server entries.")
    cmds = group.add_subparsers(dest="mcp_server_command", required=True)

    cmds.add_parser("list", parents=[common], help="List MCP servers.").set_defaults(
        func=_cmd_mcp_srv_list
    )

    get_p = cmds.add_parser("get", parents=[common], help="Inspect an MCP server.")
    get_p.add_argument("mcp_server_id", help="MCP server ID.")
    get_p.set_defaults(func=_cmd_mcp_srv_get)

    create_p = cmds.add_parser("create", parents=[common], help="Register a new MCP server.")
    create_p.add_argument("--name", required=True, help="Display name.")
    create_p.add_argument("--url", required=True, help="MCP endpoint URL.")
    create_p.add_argument("--transport", help="Transport (e.g. streamable_http, sse).")
    create_p.add_argument("--description", help="Server description.")
    ena_c = create_p.add_mutually_exclusive_group()
    ena_c.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    ena_c.add_argument("--disabled", dest="enabled", action="store_false")
    create_p.set_defaults(func=_cmd_mcp_srv_create)

    upd_p = cmds.add_parser("update", parents=[common], help="Update an MCP server.")
    upd_p.add_argument("mcp_server_id", help="MCP server ID.")
    upd_p.add_argument("--name", help="New display name.")
    upd_p.add_argument("--url", help="New endpoint URL.")
    upd_p.add_argument("--transport", help="New transport.")
    upd_p.add_argument("--description", help="New description.")
    ena_u = upd_p.add_mutually_exclusive_group()
    ena_u.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    ena_u.add_argument("--disabled", dest="enabled", action="store_false")
    upd_p.set_defaults(func=_cmd_mcp_srv_update)

    del_p = cmds.add_parser("delete", parents=[common], help="Delete an MCP server.")
    del_p.add_argument("mcp_server_id", help="MCP server ID.")
    del_p.add_argument("--yes", action="store_true", help="Confirm deletion.")
    del_p.set_defaults(func=_cmd_mcp_srv_delete)


def _cmd_mcp_srv_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/admin/mcp-servers")
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_MCP_SERVER_COLUMNS)
    return EXIT_OK


def _cmd_mcp_srv_get(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/admin/mcp-servers/{quote(args.mcp_server_id, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_MCP_SERVER_COLUMNS)
    return EXIT_OK


def _cmd_mcp_srv_create(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {"name": args.name, "url": args.url}
    if args.transport is not None:
        body["transport"] = args.transport
    if args.description is not None:
        body["description"] = args.description
    if args.enabled is not None:
        body["enabled"] = args.enabled
    with _client(args) as client:
        payload = client.post("/api/v1/admin/mcp-servers", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_MCP_SERVER_COLUMNS)
    return EXIT_OK


def _cmd_mcp_srv_update(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {}
    for key, val in (
        ("name", args.name),
        ("url", args.url),
        ("transport", args.transport),
        ("description", args.description),
        ("enabled", args.enabled),
    ):
        if val is not None:
            body[key] = val
    if not body:
        raise CliError("no mcp-server update fields specified", exit_code=EXIT_USAGE)
    with _client(args) as client:
        payload = client.patch(
            f"/api/v1/admin/mcp-servers/{quote(args.mcp_server_id, safe='')}",
            json=body,
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_MCP_SERVER_COLUMNS)
    return EXIT_OK


def _cmd_mcp_srv_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete mcp-server {args.mcp_server_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/admin/mcp-servers/{quote(args.mcp_server_id, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── mcp-token ────────────────────────────────────────────────────────────────


def _register_mcp_token(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("mcp-token", help="Manage personal /api/v1/mcp bearer tokens.")
    cmds = group.add_subparsers(dest="mcp_token_command", required=True)

    cmds.add_parser("list", parents=[common], help="List your MCP tokens.").set_defaults(
        func=_cmd_mcp_tok_list
    )

    create_p = cmds.add_parser("create", parents=[common], help="Create a personal MCP token.")
    create_p.add_argument("--name", help="Token label.")
    create_p.add_argument("--scope", choices=("read", "converse"), help="Token scope.")
    create_p.add_argument("--expires-in-days", type=int, help="Lifetime in days.")
    create_p.set_defaults(func=_cmd_mcp_tok_create)

    del_p = cmds.add_parser("delete", parents=[common], help="Revoke an MCP token.")
    del_p.add_argument("token_id", help="Token ID.")
    del_p.add_argument("--yes", action="store_true", help="Confirm revocation.")
    del_p.set_defaults(func=_cmd_mcp_tok_delete)


def _cmd_mcp_tok_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/mcp-tokens")
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_MCP_TOKEN_COLUMNS)
    return EXIT_OK


def _cmd_mcp_tok_create(args: argparse.Namespace) -> int:
    body = build_params(
        {
            "name": args.name,
            "scope": args.scope,
            "expires_in_days": args.expires_in_days,
        }
    )
    with _client(args) as client:
        payload = client.post("/api/v1/mcp-tokens", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_MCP_TOKEN_COLUMNS)
    return EXIT_OK


def _cmd_mcp_tok_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"revoke MCP token {args.token_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/mcp-tokens/{quote(args.token_id, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── api-key ──────────────────────────────────────────────────────────────────


def _parse_api_key_scopes(raw_scopes: list[str] | None) -> list[str] | None:
    if not raw_scopes:
        return None
    scopes: list[str] = []
    for entry in raw_scopes:
        for part in str(entry).split(","):
            scope = part.strip()
            if scope:
                scopes.append(scope)
    return scopes or None


def _register_api_key(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("api-key", help="Manage personal scoped API keys.")
    cmds = group.add_subparsers(dest="api_key_command", required=True)

    cmds.add_parser("list", parents=[common], help="List your API keys.").set_defaults(
        func=_cmd_api_key_list
    )

    create_p = cmds.add_parser("create", parents=[common], help="Create a personal scoped API key.")
    create_p.add_argument("--name", required=True, help="Key label.")
    create_p.add_argument(
        "--scope",
        dest="scopes",
        action="append",
        help="Scope to grant (repeat or comma-separate; default: astrabox:read,astrabox:write).",
    )
    create_p.add_argument("--expires-in-days", type=int, help="Lifetime in days.")
    create_p.set_defaults(func=_cmd_api_key_create)

    del_p = cmds.add_parser("delete", parents=[common], help="Revoke an API key.")
    del_p.add_argument("key_id", help="API key ID.")
    del_p.add_argument("--yes", action="store_true", help="Confirm revocation.")
    del_p.set_defaults(func=_cmd_api_key_delete)


def _cmd_api_key_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/api-keys")
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_API_KEY_COLUMNS)
    return EXIT_OK


def _cmd_api_key_create(args: argparse.Namespace) -> int:
    body = build_params(
        {
            "name": args.name,
            "scopes": _parse_api_key_scopes(args.scopes),
            "expires_in_days": args.expires_in_days,
        }
    )
    with _client(args) as client:
        payload = client.post("/api/v1/api-keys", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_API_KEY_CREATE_COLUMNS)
    return EXIT_OK


def _cmd_api_key_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"revoke API key {args.key_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/api-keys/{quote(args.key_id, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── user-mcp-server / skill / plugin ────────────────────────────────────────

_USER_MCP_COLUMNS = ("name", "url", "transport", "server_id", "updated_at")
_USER_SKILL_COLUMNS = ("name", "source", "skill_id", "updated_at")
_USER_PLUGIN_COLUMNS = ("name", "kind", "url", "plugin_id", "updated_at")


def _register_my_mcp_server(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("my-mcp-server", help="Manage personal remote MCP servers.")
    cmds = group.add_subparsers(dest="my_mcp_server_command", required=True)
    cmds.add_parser("list", parents=[common], help="List personal MCP servers.").set_defaults(
        func=_cmd_my_mcp_list
    )
    add_p = cmds.add_parser("create", parents=[common], help="Create a personal MCP server.")
    add_p.add_argument("--from-file", required=True, metavar="PATH", help="JSON body file or -.")
    add_p.set_defaults(func=_cmd_my_mcp_create)
    upd_p = cmds.add_parser("update", parents=[common], help="Update a personal MCP server.")
    upd_p.add_argument("server_id", help="Personal MCP server ID.")
    upd_p.add_argument("--from-file", required=True, metavar="PATH", help="JSON body file or -.")
    upd_p.set_defaults(func=_cmd_my_mcp_update)
    del_p = cmds.add_parser("delete", parents=[common], help="Delete a personal MCP server.")
    del_p.add_argument("server_id", help="Personal MCP server ID.")
    del_p.add_argument("--yes", action="store_true", help="Confirm deletion.")
    del_p.set_defaults(func=_cmd_my_mcp_delete)


def _cmd_my_mcp_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/me/mcp-servers")
    emit(payload, output=args.output, table=as_items(payload), columns=_USER_MCP_COLUMNS)
    return EXIT_OK


def _cmd_my_mcp_create(args: argparse.Namespace) -> int:
    body = read_json_object_source(args.from_file, label="personal MCP server")
    with _client(args) as client:
        payload = client.post("/api/v1/me/mcp-servers", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_USER_MCP_COLUMNS)
    return EXIT_OK


def _cmd_my_mcp_update(args: argparse.Namespace) -> int:
    body = read_json_object_source(args.from_file, label="personal MCP server")
    sid = quote(args.server_id, safe="")
    with _client(args) as client:
        payload = client.patch(f"/api/v1/me/mcp-servers/{sid}", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_USER_MCP_COLUMNS)
    return EXIT_OK


def _cmd_my_mcp_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete personal MCP server {args.server_id!r}")
    sid = quote(args.server_id, safe="")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/me/mcp-servers/{sid}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _register_skill(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("skill", help="Manage personal reusable Git Skills.")
    cmds = group.add_subparsers(dest="skill_command", required=True)
    cmds.add_parser("list", parents=[common], help="List personal Skills.").set_defaults(
        func=_cmd_skill_list
    )
    add_p = cmds.add_parser("create", parents=[common], help="Create a personal Skill.")
    add_p.add_argument("--from-file", required=True, metavar="PATH", help="JSON body file or -.")
    add_p.set_defaults(func=_cmd_skill_create)
    upd_p = cmds.add_parser("update", parents=[common], help="Update a personal Skill.")
    upd_p.add_argument("skill_id", help="Personal Skill ID.")
    upd_p.add_argument("--from-file", required=True, metavar="PATH", help="JSON body file or -.")
    upd_p.set_defaults(func=_cmd_skill_update)
    del_p = cmds.add_parser("delete", parents=[common], help="Delete a personal Skill.")
    del_p.add_argument("skill_id", help="Personal Skill ID.")
    del_p.add_argument("--yes", action="store_true", help="Confirm deletion.")
    del_p.set_defaults(func=_cmd_skill_delete)


def _cmd_skill_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/me/skills")
    emit(payload, output=args.output, table=as_items(payload), columns=_USER_SKILL_COLUMNS)
    return EXIT_OK


def _cmd_skill_create(args: argparse.Namespace) -> int:
    body = read_json_object_source(args.from_file, label="personal Skill")
    with _client(args) as client:
        payload = client.post("/api/v1/me/skills", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_USER_SKILL_COLUMNS)
    return EXIT_OK


def _cmd_skill_update(args: argparse.Namespace) -> int:
    body = read_json_object_source(args.from_file, label="personal Skill")
    sid = quote(args.skill_id, safe="")
    with _client(args) as client:
        payload = client.patch(f"/api/v1/me/skills/{sid}", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_USER_SKILL_COLUMNS)
    return EXIT_OK


def _cmd_skill_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete personal Skill {args.skill_id!r}")
    sid = quote(args.skill_id, safe="")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/me/skills/{sid}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _register_plugin(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("plugin", help="Manage personal reusable Git Plugins.")
    cmds = group.add_subparsers(dest="plugin_command", required=True)
    cmds.add_parser("list", parents=[common], help="List personal Plugins.").set_defaults(
        func=_cmd_plugin_list
    )
    add_p = cmds.add_parser("create", parents=[common], help="Create a personal Plugin.")
    add_p.add_argument("--from-file", required=True, metavar="PATH", help="JSON body file or -.")
    add_p.set_defaults(func=_cmd_plugin_create)
    upd_p = cmds.add_parser("update", parents=[common], help="Update a personal Plugin.")
    upd_p.add_argument("plugin_id", help="Personal Plugin ID.")
    upd_p.add_argument("--from-file", required=True, metavar="PATH", help="JSON body file or -.")
    upd_p.set_defaults(func=_cmd_plugin_update)
    del_p = cmds.add_parser("delete", parents=[common], help="Delete a personal Plugin.")
    del_p.add_argument("plugin_id", help="Personal Plugin ID.")
    del_p.add_argument("--yes", action="store_true", help="Confirm deletion.")
    del_p.set_defaults(func=_cmd_plugin_delete)


def _cmd_plugin_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/me/plugins")
    emit(payload, output=args.output, table=as_items(payload), columns=_USER_PLUGIN_COLUMNS)
    return EXIT_OK


def _cmd_plugin_create(args: argparse.Namespace) -> int:
    body = read_json_object_source(args.from_file, label="personal Plugin")
    with _client(args) as client:
        payload = client.post("/api/v1/me/plugins", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_USER_PLUGIN_COLUMNS)
    return EXIT_OK


def _cmd_plugin_update(args: argparse.Namespace) -> int:
    body = read_json_object_source(args.from_file, label="personal Plugin")
    pid = quote(args.plugin_id, safe="")
    with _client(args) as client:
        payload = client.patch(f"/api/v1/me/plugins/{pid}", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_USER_PLUGIN_COLUMNS)
    return EXIT_OK


def _cmd_plugin_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete personal Plugin {args.plugin_id!r}")
    pid = quote(args.plugin_id, safe="")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/me/plugins/{pid}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── connector ────────────────────────────────────────────────────────────────


def _register_connector(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("connector", help="Manage OAuth connectors and user connections.")
    cmds = group.add_subparsers(dest="connector_command", required=True)

    list_p = cmds.add_parser("list", parents=[common], help="List available or admin connectors.")
    list_p.add_argument("--admin", action="store_true", help="Use /api/v1/admin/connectors.")
    list_p.set_defaults(func=_cmd_conn_list)

    put_p = cmds.add_parser("put", parents=[common], help="Configure a connector (admin).")
    put_p.add_argument("connector_id", help="Connector ID.")
    put_p.add_argument("--client-id", help="OAuth client ID.")
    put_p.add_argument(
        "--client-secret-file",
        metavar="PATH",
        help="Read OAuth client_secret from file or - for stdin.",
    )
    put_p.set_defaults(func=_cmd_conn_put)

    del_p = cmds.add_parser("delete", parents=[common], help="Unregister a connector (admin).")
    del_p.add_argument("connector_id", help="Connector ID.")
    del_p.add_argument("--yes", action="store_true", help="Confirm deletion.")
    del_p.set_defaults(func=_cmd_conn_delete)

    ver_p = cmds.add_parser("verify", parents=[common], help="Verify a connector setup (admin).")
    ver_p.add_argument("connector_id", help="Connector ID.")
    ver_p.set_defaults(func=_cmd_conn_admin_post, op="verify")

    pub_p = cmds.add_parser("publish", parents=[common], help="Publish a connector to users (admin).")
    pub_p.add_argument("connector_id", help="Connector ID.")
    pub_p.set_defaults(func=_cmd_conn_admin_post, op="publish")

    auth_p = cmds.add_parser(
        "authorize", parents=[common], help="Start OAuth consent flow for a connector."
    )
    auth_p.add_argument("connector_id", help="Connector ID.")
    auth_p.add_argument("--open", action="store_true", help="Open authorize_url in browser.")
    auth_p.set_defaults(func=_cmd_conn_authorize)

    disc_p = cmds.add_parser(
        "disconnect", parents=[common], help="Remove your personal connection to a connector."
    )
    disc_p.add_argument("connector_id", help="Connector ID.")
    disc_p.add_argument("--yes", action="store_true", help="Confirm disconnection.")
    disc_p.set_defaults(func=_cmd_conn_disconnect)

    bind_p = cmds.add_parser(
        "bind-assistants",
        parents=[common],
        help="Enable a connected app across your Assistants.",
    )
    bind_p.add_argument("connector_id", help="Connector ID.")
    bind_p.set_defaults(func=_cmd_conn_bind_assistants)


def _cmd_conn_list(args: argparse.Namespace) -> int:
    path = "/api/v1/admin/connectors" if args.admin else "/api/v1/connectors"
    with _client(args) as client:
        payload = client.get(path)
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_CONNECTOR_COLUMNS)
    return EXIT_OK


def _cmd_conn_put(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {}
    if args.client_id is not None:
        body["client_id"] = args.client_id
    if args.client_secret_file is not None:
        body["client_secret"] = read_secret_source(
            args.client_secret_file, label="connector client_secret"
        )
    with _client(args) as client:
        payload = client.put(f"/api/v1/admin/connectors/{quote(args.connector_id, safe='')}", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_CONNECTOR_COLUMNS)
    return EXIT_OK


def _cmd_conn_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete connector {args.connector_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/admin/connectors/{quote(args.connector_id, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_conn_admin_post(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/admin/connectors/{quote(args.connector_id, safe='')}/{args.op}"
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_CONNECTOR_COLUMNS)
    return EXIT_OK


def _cmd_conn_authorize(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(f"/api/v1/connectors/{quote(args.connector_id, safe='')}/authorize")
    if args.open and isinstance(payload, Mapping) and payload.get("authorize_url"):
        webbrowser.open(str(payload["authorize_url"]))
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_conn_disconnect(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"disconnect connector {args.connector_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/connectors/{quote(args.connector_id, safe='')}/connection")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_conn_bind_assistants(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(f"/api/v1/connectors/{quote(args.connector_id, safe='')}/assistants")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── artifact ─────────────────────────────────────────────────────────────────


def _register_artifact(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("artifact", help="Manage Artifacts, versions, and shares.")
    cmds = group.add_subparsers(dest="artifact_command", required=True)

    list_p = cmds.add_parser("list", parents=[common], help="List Artifacts.")
    list_p.add_argument("--q", help="Search query.")
    list_p.add_argument("--session", help="Session ID filter.")
    list_p.add_argument("--assistant", help="Assistant ID filter.")
    list_p.add_argument("--limit", type=int, help="Maximum Artifacts.")
    list_p.add_argument("--cursor", help="Pagination cursor.")
    list_p.set_defaults(func=_cmd_art_list)

    get_p = cmds.add_parser("get", parents=[common], help="Inspect one Artifact.")
    get_p.add_argument("artifact_id", help="Artifact ID.")
    get_p.set_defaults(func=_cmd_art_get)

    upd_p = cmds.add_parser("update", parents=[common], help="Update Artifact metadata.")
    upd_p.add_argument("artifact_id", help="Artifact ID.")
    upd_p.add_argument("--title", help="New title.")
    upd_p.add_argument("--description", help="New description.")
    upd_p.set_defaults(func=_cmd_art_update)

    del_p = cmds.add_parser("delete", parents=[common], help="Delete an Artifact.")
    del_p.add_argument("artifact_id", help="Artifact ID.")
    del_p.add_argument("--yes", action="store_true", help="Confirm deletion.")
    del_p.set_defaults(func=_cmd_art_delete)

    vers = cmds.add_parser("versions", parents=[common], help="List Artifact versions.")
    vers.add_argument("artifact_id", help="Artifact ID.")
    vers.set_defaults(func=_cmd_art_versions)

    vget = cmds.add_parser("version-get", parents=[common], help="Read one Artifact version.")
    vget.add_argument("artifact_id", help="Artifact ID.")
    vget.add_argument("version", type=int, help="Version number.")
    vget.set_defaults(func=_cmd_art_vget)

    vrest = cmds.add_parser("version-restore", parents=[common], help="Restore Artifact version.")
    vrest.add_argument("artifact_id", help="Artifact ID.")
    vrest.add_argument("version", type=int, help="Version number.")
    vrest.set_defaults(func=_cmd_art_vrestore)

    share = cmds.add_parser("share", help="Manage Artifact shares.")
    scmds = share.add_subparsers(dest="artifact_share_command", required=True)
    sshow = scmds.add_parser("show", parents=[common], help="Show share settings.")
    sshow.add_argument("artifact_id", help="Artifact ID.")
    sshow.set_defaults(func=_cmd_art_share_show)

    screate = scmds.add_parser("create", parents=[common], help="Create or update share.")
    screate.add_argument("artifact_id", help="Artifact ID.")
    screate.add_argument("--access", help="Access policy.")
    screate.add_argument("--audience", help="Audience scope.")
    screate.add_argument("--expires-in", type=int, help="Expiry lifetime in seconds.")
    screate.add_argument("--version", type=int, help="Pinned Artifact version.")
    screate.set_defaults(func=_cmd_art_share_create)

    sdel = scmds.add_parser("delete", parents=[common], help="Revoke Artifact share.")
    sdel.add_argument("artifact_id", help="Artifact ID.")
    sdel.add_argument("--yes", action="store_true", help="Confirm revocation.")
    sdel.set_defaults(func=_cmd_art_share_delete)


def _cmd_art_list(args: argparse.Namespace) -> int:
    params = build_params(
        {
            "q": args.q,
            "session_id": args.session,
            "assistant_id": args.assistant,
            "limit": args.limit,
            "cursor": args.cursor,
        }
    )
    with _client(args) as client:
        payload = client.get("/api/v1/artifacts", params=params or None)
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_ARTIFACT_COLUMNS)
    return EXIT_OK


def _cmd_art_get(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_ARTIFACT_COLUMNS)
    return EXIT_OK


def _cmd_art_update(args: argparse.Namespace) -> int:
    body = build_params({"title": args.title, "description": args.description})
    if not body:
        raise CliError("specify --title or --description", exit_code=EXIT_USAGE)
    with _client(args) as client:
        payload = client.patch(f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_ARTIFACT_COLUMNS)
    return EXIT_OK


def _cmd_art_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete artifact {args.artifact_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_art_versions(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}/versions")
    items = as_items(payload)
    emit(payload, output=args.output, table=items)
    return EXIT_OK


def _cmd_art_vget(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}/versions/{int(args.version)}"
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_art_vrestore(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}/versions/{int(args.version)}/restore"
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_ARTIFACT_COLUMNS)
    return EXIT_OK


def _cmd_art_share_show(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}/share")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_art_share_create(args: argparse.Namespace) -> int:
    body = build_params(
        {
            "access": args.access,
            "audience": args.audience,
            "expires_in_seconds": args.expires_in,
            "version": args.version,
        }
    )
    with _client(args) as client:
        payload = client.post(f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}/share", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_art_share_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"revoke share for artifact {args.artifact_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/artifacts/{quote(args.artifact_id, safe='')}/share")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── sandbox ──────────────────────────────────────────────────────────────────


def _register_sandbox(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("sandbox", help="Inspect sandboxes, quotas, and idle policies (admin).")
    cmds = group.add_subparsers(dest="sandbox_command", required=True)

    list_p = cmds.add_parser("list", parents=[common], help="List sandboxes.")
    list_p.add_argument("--backend", help="Sandbox backend name.")
    add_pagination_flags(list_p, include_cursor=False, include_page_size=True)
    list_p.set_defaults(func=_cmd_sbx_list)

    get_p = cmds.add_parser("get", parents=[common], help="Inspect a sandbox.")
    get_p.add_argument("sandbox_id", help="Sandbox ID.")
    get_p.add_argument("--backend", help="Sandbox backend name.")
    get_p.set_defaults(func=_cmd_sbx_get)

    sec_p = cmds.add_parser("security", parents=[common], help="Inspect sandbox security posture.")
    sec_p.add_argument("sandbox_id", help="Sandbox ID.")
    sec_p.add_argument("--backend", help="Sandbox backend name.")
    sec_p.set_defaults(func=_cmd_sbx_security)

    diag_p = cmds.add_parser("diagnostics", parents=[common], help="Fetch sandbox diagnostics.")
    diag_p.add_argument("sandbox_id", help="Sandbox ID.")
    diag_p.add_argument("scope", help="Diagnostic scope name.")
    diag_p.add_argument("--backend", help="Sandbox backend name.")
    diag_p.set_defaults(func=_cmd_sbx_diagnostics)

    cmds.add_parser("quota", parents=[common], help="Read sandbox quota usage.").set_defaults(
        func=_cmd_sbx_quota
    )

    idle_p = cmds.add_parser("idle-action", parents=[common], help="Show sandbox idle policy.")
    idle_p.add_argument("--backend", help="Sandbox backend name.")
    idle_p.set_defaults(func=_cmd_sbx_idle_action)

    cmds.add_parser("idle-sweep", parents=[common], help="Trigger sandbox idle sweep.").set_defaults(
        func=_cmd_sbx_idle_sweep
    )


def _cmd_sbx_list(args: argparse.Namespace) -> int:
    params = build_params(
        {"backend": args.backend, "page": args.page, "page_size": args.page_size}
    )
    with _client(args) as client:
        payload = client.get("/api/v1/admin/sandboxes", params=params or None)
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_SANDBOX_COLUMNS)
    return EXIT_OK


def _cmd_sbx_get(args: argparse.Namespace) -> int:
    params = build_params({"backend": args.backend})
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/admin/sandboxes/{quote(args.sandbox_id, safe='')}",
            params=params or None,
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_SANDBOX_COLUMNS)
    return EXIT_OK


def _cmd_sbx_security(args: argparse.Namespace) -> int:
    params = build_params({"backend": args.backend})
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/admin/sandboxes/{quote(args.sandbox_id, safe='')}/security",
            params=params or None,
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_sbx_diagnostics(args: argparse.Namespace) -> int:
    params = build_params({"backend": args.backend})
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/admin/sandboxes/{quote(args.sandbox_id, safe='')}/diagnostics/{quote(args.scope, safe='')}",
            params=params or None,
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_sbx_quota(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/admin/sandbox-quota")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_sbx_idle_action(args: argparse.Namespace) -> int:
    params = build_params({"backend": args.backend})
    with _client(args) as client:
        payload = client.get("/api/v1/admin/sandbox-idle-action", params=params or None)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_sbx_idle_sweep(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post("/api/v1/admin/sandbox-idle-sweep")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


# ── system ───────────────────────────────────────────────────────────────────


def _register_system(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser("system", help="Inspect server health, logs, errors, and integrations.")
    cmds = group.add_subparsers(dest="system_command", required=True)

    cmds.add_parser("overview", parents=[common], help="System overview (admin).").set_defaults(
        func=_cmd_sys_simple, path="/api/v1/admin/system/overview"
    )

    health_p = cmds.add_parser("health", parents=[common], help="Process health details.")
    health_p.add_argument("--admin-api", action="store_true", help="Call /api/v1/admin-api/process/health.")
    health_p.set_defaults(func=_cmd_sys_health)

    err_p = cmds.add_parser("errors", parents=[common], help="Recent server error logs.")
    err_p.add_argument("--limit", type=int, help="Maximum error entries.")
    err_p.add_argument("--admin-api", action="store_true", help="Call /api/v1/admin-api/errors.")
    err_p.set_defaults(func=_cmd_sys_errors)

    logs_p = cmds.add_parser("logs", parents=[common], help="Query server logs (admin).")
    logs_p.add_argument("--lines", type=int, help="Number of trailing lines.")
    logs_p.add_argument("--level", help="Log level filter.")
    logs_p.add_argument("--keyword", help="Keyword filter.")
    logs_p.add_argument("--file", help="Log filename.")
    logs_p.set_defaults(func=_cmd_sys_logs)

    cmds.add_parser("integrations", parents=[common], help="Admin integrations summary.").set_defaults(
        func=_cmd_sys_simple, path="/api/v1/admin/integrations"
    )
    cmds.add_parser(
        "extension-provider", parents=[common], help="Installed extension provider metadata."
    ).set_defaults(func=_cmd_sys_simple, path="/api/v1/extension-provider")
    cmds.add_parser(
        "navigation-summary", parents=[common], help="Admin navigation badge counts."
    ).set_defaults(func=_cmd_sys_simple, path="/api/v1/admin/navigation-summary")


def _cmd_sys_simple(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(args.path)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_sys_health(args: argparse.Namespace) -> int:
    path = "/api/v1/admin-api/process/health" if args.admin_api else "/api/v1/admin/process/health"
    with _client(args) as client:
        payload = client.get(path)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_sys_errors(args: argparse.Namespace) -> int:
    path = "/api/v1/admin-api/errors" if args.admin_api else "/api/v1/admin/errors"
    params = build_params({"limit": args.limit})
    with _client(args) as client:
        payload = client.get(path, params=params or None)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_sys_logs(args: argparse.Namespace) -> int:
    params = build_params(
        {"lines": args.lines, "level": args.level, "keyword": args.keyword, "file": args.file}
    )
    with _client(args) as client:
        payload = client.get("/api/v1/admin/logs", params=params or None)
    emit(payload, output=args.output)
    return EXIT_OK


# ── api (generic authenticated escape hatch) ────────────────────────────────


def _register_api(subparsers: Any, common: argparse.ArgumentParser) -> None:
    api_p = subparsers.add_parser(
        "api",
        parents=[common],
        help="Send an authenticated HTTP request to any AstraBox endpoint.",
        description=(
            "Universal escape hatch for any HTTP endpoint using the same endpoint "
            "and token configuration as every other CLI subcommand."
        ),
    )
    api_p.add_argument(
        "method",
        type=str.upper,
        choices=("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"),
        help="HTTP method.",
    )
    api_p.add_argument("path", help="Endpoint path (e.g. /api/v1/agents).")
    api_p.add_argument(
        "-q",
        "--query",
        action="append",
        dest="queries",
        default=[],
        metavar="KEY=VALUE",
        help="Query parameter (repeatable).",
    )
    api_p.add_argument(
        "-H",
        "--header",
        action="append",
        dest="headers",
        default=[],
        metavar="KEY=VALUE",
        help="Extra HTTP header (repeatable).",
    )
    body_grp = api_p.add_mutually_exclusive_group()
    body_grp.add_argument("-f", "--file", metavar="PATH", help="Request body file or - for stdin.")
    body_grp.add_argument("--data", help="Inline JSON or raw request body string.")
    api_p.add_argument(
        "--raw",
        action="store_true",
        help="Return raw HTTP status, headers, and body without unwrapping the API envelope.",
    )
    api_p.set_defaults(func=_cmd_api)


def _cmd_api(args: argparse.Namespace) -> int:
    path = args.path if str(args.path).startswith("/") else f"/{args.path}"
    params = parse_kv_pairs(args.queries, flag="--query")
    headers = parse_kv_pairs(args.headers, flag="--header")
    json_body: Any = None
    content_body: bytes | None = None

    if args.file is not None:
        raw_bytes = read_bytes_source(args.file, label="request body")
        try:
            json_body = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            content_body = raw_bytes
    elif args.data is not None:
        try:
            json_body = json.loads(args.data)
        except ValueError:
            content_body = args.data.encode("utf-8")
            headers.setdefault("content-type", "text/plain; charset=utf-8")

    with _client(args) as client:
        response = client.request_raw(
            args.method,
            path,
            json=json_body,
            content=content_body,
            params=params or None,
            headers=headers or None,
        )
        if args.raw:
            try:
                parsed_body: Any = response.json()
            except ValueError:
                parsed_body = response.text
            out = {
                "status": response.status_code,
                "headers": dict(response.headers),
                "body": parsed_body,
            }
            if args.output == FORMAT_JSON:
                emit(out, output=FORMAT_JSON)
            else:
                emit(out, output=args.output)
            return EXIT_OK if response.status_code < 400 else EXIT_FAILED
        unwrapped = client._unwrap(response, method=args.method, path=path)
    emit(unwrapped, output=args.output)
    return EXIT_OK


__all__ = ["register"]
