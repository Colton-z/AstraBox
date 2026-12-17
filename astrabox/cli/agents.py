"""Manage the Agent catalog, versions, access policies, extensions, and vaults."""

from __future__ import annotations

import argparse
import time
import uuid
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from astrabox.cli.client import ApiClient, as_items, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.inputs import (
    add_pagination_flags,
    build_params,
    read_bytes_source,
    read_json_object_source,
    read_secret_source,
    read_text_source,
    require_confirmation,
)
from astrabox.cli.output import EXIT_OK, EXIT_USAGE, CliError, emit
from astrabox.cli.vaults import register_bindings
from astrabox.common.utils.webhook_signature import webhook_signature

_CATEGORY_ADMIN = "/api/v1/admin/agent-categories"
_CATEGORY_COLUMNS = ("name", "category_id", "position")
_AGENT_COLUMNS = ("name", "model", "runtime_profile_name", "enabled", "version", "agent_id")
_SESSION_COLUMNS = ("session_id", "title", "state", "created_at")
_VERSION_COLUMNS = ("version", "created_by", "created_at")

_AGENT_WRITABLE_KEYS = (
    "a2a_access",
    "a2a_agent_ids",
    "artifacts_enabled",
    "categories",
    "default_repo",
    "description",
    "display_meta",
    "enabled",
    "engine_options",
    "exposure_mode",
    "idle_hibernate_seconds",
    "mcp_servers",
    "model",
    "model_account_id",
    "name",
    "packages",
    "prepared_capacity",
    "runtime_profile_name",
    "skills",
    "system",
    "terminal_panel",
    "use_cases",
    "version",
)


def register(subparsers: Any) -> None:
    """Add the Agent management commands to the top-level parser."""
    command = subparsers.add_parser(
        "agent",
        help="Manage Agents, delegate tasks, inspect prewarm state, and configure access and bindings.",
    )
    commands = command.add_subparsers(dest="agent_command", required=True)
    common = connection_flags()

    listing = commands.add_parser("list", parents=[common], help="List Agents.")
    listing.add_argument("--q", help="Filter Agents by search query.")
    listing.add_argument("--status", help="Filter by status.")
    listing.add_argument("--sort", help="Sort order.")
    add_pagination_flags(listing)
    listing.set_defaults(func=_cmd_list_agents)

    get_cmd = commands.add_parser("get", parents=[common], help="Inspect one Agent.")
    get_cmd.add_argument("agent_id", help="Agent ID.")
    get_cmd.set_defaults(func=_cmd_get_agent)

    tags = commands.add_parser("tags", parents=[common], help="List Agent tags.")
    tags.set_defaults(func=_cmd_list_tags)

    create_agent = commands.add_parser("create", parents=[common], help="Create an Agent.")
    create_agent.add_argument("--name", help="Agent slug/name.")
    create_agent.add_argument("--model", help="Model identifier.")
    create_agent.add_argument("--runtime-profile", help="RuntimeProfile name.")
    create_agent.add_argument("--description", help="Agent description.")
    create_agent.add_argument("--system", help="System prompt.")
    ena_create = create_agent.add_mutually_exclusive_group()
    ena_create.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    ena_create.add_argument("--disabled", dest="enabled", action="store_false")
    create_agent.add_argument("--from-file", metavar="PATH", help="Full Agent JSON payload or -.")
    create_agent.set_defaults(func=_cmd_create_agent)

    update_agent = commands.add_parser("update", parents=[common], help="Update an Agent.")
    update_agent.add_argument("agent_id", help="Agent ID.")
    update_agent.add_argument("--name", help="Agent slug/name.")
    update_agent.add_argument("--model", help="Model identifier.")
    update_agent.add_argument("--runtime-profile", help="RuntimeProfile name.")
    update_agent.add_argument("--description", help="Agent description.")
    update_agent.add_argument("--system", help="System prompt.")
    update_agent.add_argument("--version", type=int, help="Optimistic concurrency version.")
    ena_update = update_agent.add_mutually_exclusive_group()
    ena_update.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    ena_update.add_argument("--disabled", dest="enabled", action="store_false")
    update_agent.add_argument("--from-file", metavar="PATH", help="Full Agent JSON payload or -.")
    update_agent.set_defaults(func=_cmd_update_agent)

    delete_agent = commands.add_parser("delete", parents=[common], help="Delete an Agent.")
    delete_agent.add_argument("agent_id", help="Agent ID.")
    delete_agent.add_argument("--yes", action="store_true", help="Confirm permanent deletion.")
    delete_agent.set_defaults(func=_cmd_delete_agent)

    fav = commands.add_parser("favorite", parents=[common], help="Favorite or unfavorite an Agent.")
    fav.add_argument("agent_id", help="Agent ID.")
    fav.add_argument("--remove", action="store_true", help="Remove from favorites.")
    fav.set_defaults(func=_cmd_favorite)

    sessions = commands.add_parser("sessions", parents=[common], help="List an Agent's Sessions.")
    sessions.add_argument("agent_id", help="Agent ID.")
    sessions.add_argument("--limit", type=int, help="Maximum Sessions to return.")
    sessions.set_defaults(func=_cmd_agent_sessions)

    start_conv = commands.add_parser(
        "start-conversation",
        parents=[common],
        help="Start a new Session on an Agent.",
    )
    start_conv.add_argument("agent_id", help="Agent ID.")
    start_conv.set_defaults(func=_cmd_start_conversation)

    tasks = commands.add_parser("task", help="Delegate work to an Agent over A2A.")
    task_cmds = tasks.add_subparsers(dest="task_command", required=True)
    for action, description in (
        ("start", "Start a new conversation and submit its first task."),
        ("get", "Read a task's status, result and pending interaction."),
        ("follow-up", "Submit a new task in an existing task's conversation."),
        ("answer", "Answer an existing task's explicit interaction."),
    ):
        cmd = task_cmds.add_parser(action, parents=[common], help=description)
        cmd.add_argument("agent_id", help="Target Agent ID.")
        if action != "start":
            cmd.add_argument("task_id", help="A task ID from this target Agent.")
        if action != "get":
            cmd.add_argument("--message-id", required=True, help="Stable ID. Reuse only for an identical retry.")
        if action in {"start", "follow-up"}:
            text = cmd.add_mutually_exclusive_group(required=True)
            text.add_argument("--message", help="Text to send.")
            text.add_argument("--message-file", help="UTF-8 text file, or - for stdin.")
        if action == "answer":
            cmd.add_argument("--interaction-id", required=True, help="Pending interaction from task get.")
            cmd.add_argument("--answer-file", required=True, help="Authorized JSON answer object, or - for stdin.")
        cmd.set_defaults(func=_cmd_task)

    versions = commands.add_parser("versions", parents=[common], help="List Agent revisions.")
    versions.add_argument("agent_id", help="Agent ID.")
    versions.add_argument("--limit", type=int, help="Maximum versions to return.")
    versions.add_argument("--before", type=int, help="Version cursor.")
    versions.set_defaults(func=_cmd_versions)

    ver_show = commands.add_parser("version-show", parents=[common], help="Inspect one Agent version.")
    ver_show.add_argument("agent_id", help="Agent ID.")
    ver_show.add_argument("version", type=int, help="Version number.")
    ver_show.set_defaults(func=_cmd_version_show)

    ver_diff = commands.add_parser("version-diff", parents=[common], help="Diff Agent version changes.")
    ver_diff.add_argument("agent_id", help="Agent ID.")
    ver_diff.add_argument("version", type=int, help="Target version number.")
    ver_diff.add_argument("--base", type=int, help="Base version to diff against.")
    ver_diff.set_defaults(func=_cmd_version_diff)

    ver_restore = commands.add_parser(
        "version-restore",
        parents=[common],
        help="Restore an Agent to a previous version.",
    )
    ver_restore.add_argument("agent_id", help="Agent ID.")
    ver_restore.add_argument("version", type=int, help="Version number to restore.")
    ver_restore.set_defaults(func=_cmd_version_restore)

    prewarm = commands.add_parser("prewarm", help="Inspect or refresh Agent prepared runtime.")
    prewarm_cmds = prewarm.add_subparsers(dest="prewarm_command", required=True)
    pw_status = prewarm_cmds.add_parser("status", parents=[common], help="Show prepared-runtime status.")
    pw_status.add_argument("agent_id", help="Agent ID.")
    pw_status.set_defaults(func=_cmd_prewarm_status)
    pw_refresh = prewarm_cmds.add_parser("refresh", parents=[common], help="Refresh prepared runtime.")
    pw_refresh.add_argument("agent_id", help="Agent ID.")
    pw_refresh.set_defaults(func=_cmd_prewarm_refresh)

    hooks = prewarm_cmds.add_parser("webhook", help="Manage external prewarm triggers.")
    hook_cmds = hooks.add_subparsers(dest="webhook_command", required=True)
    for action, description in (
        ("list", "List prewarm webhook URLs and last accepted deliveries."),
        ("create", "Create a webhook and print its secret once."),
        ("rotate", "Replace the secret immediately, keeping the URL."),
        ("delete", "Revoke the webhook immediately."),
    ):
        cmd = hook_cmds.add_parser(action, parents=[common], help=description)
        cmd.add_argument("agent_id", help="Agent ID.")
        if action == "create":
            cmd.add_argument("--name", default="default", help="Unique name for this Agent.")
        if action in {"rotate", "delete"}:
            cmd.add_argument("webhook_id", help="Webhook ID.")
            cmd.add_argument("--yes", action="store_true", help="Confirm invalidating the secret.")
        cmd.set_defaults(func=_cmd_prewarm_webhooks)

    trigger = hook_cmds.add_parser(
        "trigger", parents=[common], help="Sign and send a real prewarm request.",
    )
    trigger.add_argument("webhook_id", help="Webhook ID.")
    trigger.add_argument("--secret-file", required=True, help="Secret file or - for stdin.")
    trigger.add_argument("--payload-file", help="Optional raw request body or - for stdin.")
    trigger.add_argument("--idempotency-key", help="Reuse the same key when retrying a request.")
    trigger.set_defaults(func=_cmd_trigger_prewarm_webhook)

    hibernate = commands.add_parser("hibernate", parents=[common], help="Hibernate Agent runtimes.")
    hibernate.add_argument("agent_id", help="Agent ID.")
    hibernate.set_defaults(func=_cmd_hibernate_agent)

    wake = commands.add_parser("wake", parents=[common], help="Wake Agent runtimes.")
    wake.add_argument("agent_id", help="Agent ID.")
    wake.set_defaults(func=_cmd_wake_agent)

    mcp_servers = commands.add_parser("mcp-servers", help="Manage Agent MCP server bindings.")
    mcp_cmds = mcp_servers.add_subparsers(dest="agent_mcp_command", required=True)
    mcp_show = mcp_cmds.add_parser("show", parents=[common], help="List bound MCP servers.")
    mcp_show.add_argument("agent_id", help="Agent ID.")
    mcp_show.set_defaults(func=_cmd_mcp_servers)
    mcp_set = mcp_cmds.add_parser("set", parents=[common], help="Replace Agent MCP server list.")
    mcp_set.add_argument("agent_id", help="Agent ID.")
    mcp_set.add_argument("--server", action="append", dest="mcp_server_ids", default=[], metavar="ID")
    mcp_set.add_argument("--clear", action="store_true", help="Clear all MCP server bindings.")
    mcp_set.set_defaults(func=_cmd_mcp_servers)

    extensions = commands.add_parser("extensions", help="Manage Agent MCP and skill extensions.")
    ext_cmds = extensions.add_subparsers(dest="agent_ext_command", required=True)
    ext_show = ext_cmds.add_parser("show", parents=[common], help="Show Agent extensions.")
    ext_show.add_argument("agent_id", help="Agent ID.")
    ext_show.set_defaults(func=_cmd_extensions)
    ext_set = ext_cmds.add_parser("set", parents=[common], help="Replace Agent extensions.")
    ext_set.add_argument("agent_id", help="Agent ID.")
    ext_set.add_argument("--mcp-server", action="append", dest="mcp_server_ids", default=[], metavar="ID")
    ext_set.add_argument("--skill", action="append", dest="skill_ids", default=[], metavar="ID")
    ext_set.set_defaults(func=_cmd_extensions)

    connectors = commands.add_parser("connectors", help="Manage connectors bound to an Agent.")
    conn_cmds = connectors.add_subparsers(dest="agent_connector_command", required=True)
    conn_list = conn_cmds.add_parser("list", parents=[common], help="List Agent connectors.")
    conn_list.add_argument("agent_id", help="Agent ID.")
    conn_list.set_defaults(func=_cmd_connectors_list)
    conn_bind = conn_cmds.add_parser("bind", parents=[common], help="Enable a connector on an Agent.")
    conn_bind.add_argument("agent_id", help="Agent ID.")
    conn_bind.add_argument("connector_id", help="Connector ID.")
    conn_bind.set_defaults(func=_cmd_connector_toggle, enable=True)
    conn_unbind = conn_cmds.add_parser("unbind", parents=[common], help="Disable a connector on an Agent.")
    conn_unbind.add_argument("agent_id", help="Agent ID.")
    conn_unbind.add_argument("connector_id", help="Connector ID.")
    conn_unbind.set_defaults(func=_cmd_connector_toggle, enable=False)

    card = commands.add_parser("card", parents=[common], help="Fetch the Agent's A2A agent card.")
    card.add_argument("agent_id", help="Agent ID.")
    card.set_defaults(func=_cmd_agent_card)

    cfg_schema = commands.add_parser(
        "config-schema", parents=[common], help="Read user-facing agent-configuration schema."
    )
    cfg_schema.set_defaults(func=_cmd_config_schema)

    cfg_profiles = commands.add_parser(
        "config-profiles", parents=[common], help="List selectable RuntimeProfiles."
    )
    cfg_profiles.add_argument("--session-kind", help="Optional session kind filter.")
    cfg_profiles.set_defaults(func=_cmd_config_profiles)

    cfg_models = commands.add_parser(
        "config-models", parents=[common], help="List models offered by a RuntimeProfile."
    )
    cfg_models.add_argument("profile", help="RuntimeProfile name.")
    cfg_models.set_defaults(func=_cmd_config_models)

    category = commands.add_parser("category", help="Manage the Agent category catalog.")
    categories = category.add_subparsers(dest="category_command", required=True)
    create = categories.add_parser("create", parents=[common], help="Create an Agent category.")
    create.add_argument("name", help="The category's display name.")
    create.set_defaults(func=_cmd_save_category)

    rename = categories.add_parser("rename", parents=[common], help="Rename an Agent category.")
    rename.add_argument("category_id", help="Category ID from astrabox get agent-categories.")
    rename.add_argument("name", help="The new display name.")
    rename.set_defaults(func=_cmd_save_category)

    reorder = categories.add_parser("reorder", parents=[common], help="Replace the category order.")
    reorder.add_argument(
        "category_ids", nargs="+", metavar="CATEGORY_ID",
        help="Every category ID exactly once in the desired order.",
    )
    reorder.set_defaults(func=_cmd_reorder_categories)

    delete = categories.add_parser(
        "delete", parents=[common], help="Delete a category and unassign it from its Agents."
    )
    delete.add_argument("category_id", help="Category ID from astrabox get agent-categories.")
    delete.add_argument(
        "--yes", action="store_true", required=True,
        help="Required acknowledgement that this removes the category from its Agents.",
    )
    delete.set_defaults(func=_cmd_delete_category)

    access = commands.add_parser("access", help="Read or replace an Agent's access policy.")
    policies = access.add_subparsers(dest="access_command", required=True)
    show_access = policies.add_parser("show", parents=[common], help="Show the current policy.")
    show_access.add_argument("agent_id", help="Agent ID from astrabox get agents.")
    show_access.set_defaults(func=_cmd_access)

    set_access = policies.add_parser("set", parents=[common], help="Replace the complete policy.")
    set_access.add_argument("agent_id", help="Agent ID from astrabox get agents.")
    set_access.add_argument("--visibility", required=True, help="public, private or allowlist.")
    set_access.add_argument(
        "--admins", nargs="*", required=True, metavar="USER_ID",
        help="Agent manager IDs. Supply the flag alone to clear this list.",
    )
    set_access.add_argument(
        "--allowed-user-ids", nargs="*", required=True, metavar="USER_ID",
        help="User IDs admitted in allowlist mode. Supply the flag alone to clear this list.",
    )
    set_access.set_defaults(func=_cmd_access)

    register_bindings(commands, target="agent")


def _client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token))


def _cmd_list_agents(args: argparse.Namespace) -> int:
    params = build_params(
        {
            "q": args.q,
            "status": args.status,
            "sort": args.sort,
            "page": args.page,
            "limit": args.limit,
            "cursor": args.cursor,
        }
    )
    with _client(args) as client:
        payload = client.get("/api/v1/agents", params=params or None)
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_AGENT_COLUMNS)
    return EXIT_OK


def _cmd_get_agent(args: argparse.Namespace) -> int:
    with _client(args) as client:
        agent = client.get(f"/api/v1/agents/{quote(args.agent_id, safe='')}")
    rows = [agent] if isinstance(agent, Mapping) else []
    emit(agent, output=args.output, table=rows, columns=_AGENT_COLUMNS)
    return EXIT_OK


def _cmd_list_tags(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/agent-tags")
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=("name",))
    return EXIT_OK


def _cmd_create_agent(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {}
    if args.from_file is not None:
        body.update(read_json_object_source(args.from_file, label="agent JSON"))
    for key, val in (
        ("name", args.name),
        ("model", args.model),
        ("runtime_profile_name", args.runtime_profile),
        ("description", args.description),
        ("system", args.system),
        ("enabled", args.enabled),
    ):
        if val is not None:
            body[key] = val
    for required in ("name", "model", "runtime_profile_name"):
        if not str(body.get(required) or "").strip():
            raise CliError(
                f"{required} is required (pass CLI flags or --from-file)",
                exit_code=EXIT_USAGE,
            )
    with _client(args) as client:
        created = client.post("/api/v1/agents", json=body)
    rows = [created] if isinstance(created, Mapping) else []
    emit(created, output=args.output, table=rows, columns=_AGENT_COLUMNS)
    return EXIT_OK


def _cmd_update_agent(args: argparse.Namespace) -> int:
    agent_id = quote(args.agent_id, safe="")
    with _client(args) as client:
        if args.from_file is not None:
            body = read_json_object_source(args.from_file, label="agent JSON")
        else:
            existing = client.get(f"/api/v1/agents/{agent_id}")
            if not isinstance(existing, Mapping):
                raise CliError(f"unexpected response for agent {args.agent_id!r}")
            body = {key: existing[key] for key in _AGENT_WRITABLE_KEYS if key in existing}
        for key, val in (
            ("name", args.name),
            ("model", args.model),
            ("runtime_profile_name", args.runtime_profile),
            ("description", args.description),
            ("system", args.system),
            ("enabled", args.enabled),
            ("version", args.version),
        ):
            if val is not None:
                body[key] = val
        updated = client.put(f"/api/v1/agents/{agent_id}", json=body)
    rows = [updated] if isinstance(updated, Mapping) else []
    emit(updated, output=args.output, table=rows, columns=_AGENT_COLUMNS)
    return EXIT_OK


def _cmd_delete_agent(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete agent {args.agent_id!r}")
    with _client(args) as client:
        deleted = client.delete(f"/api/v1/agents/{quote(args.agent_id, safe='')}")
    rows = [deleted] if isinstance(deleted, Mapping) else []
    emit(deleted, output=args.output, table=rows)
    return EXIT_OK


def _cmd_favorite(args: argparse.Namespace) -> int:
    path = f"/api/v1/agents/{quote(args.agent_id, safe='')}/favorite"
    with _client(args) as client:
        result = client.delete(path) if args.remove else client.put(path)
    rows = [result] if isinstance(result, Mapping) else []
    emit(result, output=args.output, table=rows)
    return EXIT_OK


def _cmd_agent_sessions(args: argparse.Namespace) -> int:
    params = build_params({"limit": args.limit})
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/agents/{quote(args.agent_id, safe='')}/sessions",
            params=params or None,
        )
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_SESSION_COLUMNS)
    return EXIT_OK


def _cmd_start_conversation(args: argparse.Namespace) -> int:
    with _client(args) as client:
        started = client.post(
            f"/api/v1/agents/{quote(args.agent_id, safe='')}/conversations",
            json={},
        )
    rows = [started] if isinstance(started, Mapping) else []
    emit(started, output=args.output, table=rows, columns=("session_id", "agent_id"))
    return EXIT_OK


def _task_rpc(client: ApiClient, agent_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Use the Agent's A2A 1.0 binding. JSON-RPC errors can arrive over HTTP 200."""
    request_id = str(uuid.uuid4())
    response = client.post(
        f"/api/v1/agents/{quote(agent_id, safe='')}/a2a",
        headers={"A2A-Version": "1.0"},
        json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
    )
    if not isinstance(response, dict) or response.get("jsonrpc") != "2.0" or response.get("id") != request_id:
        raise CliError("Invalid A2A response")
    error = response.get("error")
    if isinstance(error, dict):
        raise CliError(str(error.get("message") or "A2A request failed"), details={"rpc_code": error.get("code")})
    task = response.get("result")
    if method == "SendMessage" and isinstance(task, dict):
        task = task.get("task")
    if (
        not isinstance(task, dict) or not task.get("id") or not task.get("contextId")
        or not isinstance(task.get("metadata"), dict) or not task["metadata"].get("session_id")
        or not isinstance(task.get("status"), dict) or not task["status"].get("state")
    ):
        raise CliError("A2A response did not include a task, context, Session and state")
    if method == "GetTask" and task["id"] != params["id"]:
        raise CliError("A2A response identified a different task")
    return task


def _cmd_task(args: argparse.Namespace) -> int:
    action = args.task_command
    if action != "get" and not args.message_id.strip():
        raise CliError("--message-id must not be blank", exit_code=EXIT_USAGE)
    with _client(args) as client:
        if action == "get":
            task = _task_rpc(client, args.agent_id, "GetTask", {"id": args.task_id})
        else:
            message: dict[str, Any] = {"role": "ROLE_USER", "messageId": args.message_id}
            if action == "answer":
                answer = read_json_object_source(args.answer_file, label="interaction answer")
                message["taskId"] = args.task_id
                message["parts"] = [{"data": {"interaction_id": args.interaction_id, "answer": answer}}]
            else:
                text = (read_text_source(args.message_file, label="message")
                        if args.message_file is not None else args.message)
                if not text.strip():
                    raise CliError("Message must not be blank", exit_code=EXIT_USAGE)
                message["parts"] = [{"text": text}]
                if action == "follow-up":
                    # An unknown context would start another conversation. Resolve one the caller owns.
                    previous = _task_rpc(client, args.agent_id, "GetTask", {"id": args.task_id})
                    message["contextId"] = previous["contextId"]
            task = _task_rpc(client, args.agent_id, "SendMessage", {
                "message": message, "configuration": {"returnImmediately": True},
            })
    payload = {"task": task, "context_id": task["contextId"], "session_id": task["metadata"]["session_id"]}
    row = {"task_id": task["id"], "state": task["status"]["state"], "session_id": payload["session_id"],
           "context_id": payload["context_id"]}
    emit(payload, output=args.output, table=None if action == "get" else [row])
    return EXIT_OK


def _cmd_versions(args: argparse.Namespace) -> int:
    params = build_params({"limit": args.limit, "before": args.before})
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/agents/{quote(args.agent_id, safe='')}/versions",
            params=params or None,
        )
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_VERSION_COLUMNS)
    return EXIT_OK


def _cmd_version_show(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/agents/{quote(args.agent_id, safe='')}/versions/{int(args.version)}"
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_version_diff(args: argparse.Namespace) -> int:
    params = build_params({"base": args.base})
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/agents/{quote(args.agent_id, safe='')}/versions/{int(args.version)}/changes",
            params=params or None,
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_version_restore(args: argparse.Namespace) -> int:
    ver = int(args.version)
    with _client(args) as client:
        restored = client.post(
            f"/api/v1/agents/{quote(args.agent_id, safe='')}/versions/{ver}/restore",
            json={"version": ver},
        )
    rows = [restored] if isinstance(restored, Mapping) else []
    emit(restored, output=args.output, table=rows, columns=_AGENT_COLUMNS)
    return EXIT_OK


def _cmd_prewarm_status(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/agents/{quote(args.agent_id, safe='')}/prepared-runtime")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_prewarm_refresh(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/agents/{quote(args.agent_id, safe='')}/prepared-runtime/refresh"
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_prewarm_webhooks(args: argparse.Namespace) -> int:
    path = f"/api/v1/agents/{quote(args.agent_id, safe='')}/prepared-runtime/webhooks"
    action = args.webhook_command
    if action in {"rotate", "delete"}:
        require_confirmation(args.yes, action=f"{action} prewarm webhook {args.webhook_id!r}")
        path += f"/{quote(args.webhook_id, safe='')}"
    with _client(args) as client:
        if action == "list":
            payload = client.get(path)
            emit(payload, output=args.output, table=as_items(payload),
                 columns=("name", "webhook_id", "url", "last_triggered_at"))
            return EXIT_OK
        if action == "create":
            payload = client.post(path, json={"name": args.name})
        elif action == "rotate":
            payload = client.post(f"{path}/rotate")
        else:
            payload = client.delete(path)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_trigger_prewarm_webhook(args: argparse.Namespace) -> int:
    if args.secret_file == "-" and args.payload_file == "-":
        raise CliError("only one input can use stdin", exit_code=EXIT_USAGE)
    secret = read_secret_source(args.secret_file, label="prewarm webhook secret")
    body = read_bytes_source(args.payload_file, label="payload") if args.payload_file else b""
    timestamp = str(int(time.time()))
    headers = {
        "X-Webhook-Timestamp": timestamp,
        "X-Webhook-Signature": webhook_signature(secret, timestamp, body),
    }
    if args.idempotency_key:
        headers["Idempotency-Key"] = args.idempotency_key
    path = f"/api/v1/prewarm-webhooks/{quote(args.webhook_id, safe='')}"
    with _client(args) as client:
        response = client.request_raw("POST", path, content=body, headers=headers)
        payload = client._unwrap(response, method="POST", path=path)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_hibernate_agent(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(f"/api/v1/agents/{quote(args.agent_id, safe='')}/hibernate")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_wake_agent(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(f"/api/v1/agents/{quote(args.agent_id, safe='')}/wake")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_mcp_servers(args: argparse.Namespace) -> int:
    path = f"/api/v1/admin/agents/{quote(args.agent_id, safe='')}/mcp-servers"
    with _client(args) as client:
        if args.agent_mcp_command == "set":
            ids = [] if args.clear else list(args.mcp_server_ids)
            payload = client.put(path, json={"mcp_server_ids": ids})
        else:
            payload = client.get(path)
    items = as_items(payload)
    emit(payload, output=args.output, table=items)
    return EXIT_OK


def _cmd_extensions(args: argparse.Namespace) -> int:
    path = f"/api/v1/agents/{quote(args.agent_id, safe='')}/extensions"
    with _client(args) as client:
        if args.agent_ext_command == "set":
            payload = client.put(
                path,
                json={
                    "mcp_server_ids": list(args.mcp_server_ids),
                    "skill_ids": list(args.skill_ids),
                },
            )
        else:
            payload = client.get(path)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_connectors_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/agents/{quote(args.agent_id, safe='')}/connectors")
    items = as_items(payload)
    emit(payload, output=args.output, table=items)
    return EXIT_OK


def _cmd_connector_toggle(args: argparse.Namespace) -> int:
    path = (
        f"/api/v1/agents/{quote(args.agent_id, safe='')}/connectors/"
        f"{quote(args.connector_id, safe='')}"
    )
    with _client(args) as client:
        payload = client.put(path) if args.enable else client.delete(path)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_agent_card(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/agents/{quote(args.agent_id, safe='')}/.well-known/agent-card.json"
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_config_schema(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get("/api/v1/agent-configuration/schema")
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_config_profiles(args: argparse.Namespace) -> int:
    params = build_params({"session_kind": args.session_kind})
    with _client(args) as client:
        payload = client.get(
            "/api/v1/agent-configuration/runtime-profiles",
            params=params or None,
        )
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=("name", "enabled", "endpoint_provider"))
    return EXIT_OK


def _cmd_config_models(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/agent-configuration/runtime-profiles/{quote(args.profile, safe='')}/models"
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_save_category(args: argparse.Namespace) -> int:
    body = {"name": args.name}
    with _client(args) as client:
        if args.category_command == "rename":
            path = f"{_CATEGORY_ADMIN}/{quote(args.category_id, safe='')}"
            category = client.put(path, json=body)
        else:
            category = client.post(_CATEGORY_ADMIN, json=body)
    emit(category, output=args.output, table=[category], columns=_CATEGORY_COLUMNS)
    return EXIT_OK


def _cmd_reorder_categories(args: argparse.Namespace) -> int:
    with _client(args) as client:
        categories = client.put(f"{_CATEGORY_ADMIN}/order", json={"category_ids": args.category_ids})
    emit(categories, output=args.output, table=categories, columns=_CATEGORY_COLUMNS)
    return EXIT_OK


def _cmd_delete_category(args: argparse.Namespace) -> int:
    path = f"{_CATEGORY_ADMIN}/{quote(args.category_id, safe='')}"
    with _client(args) as client:
        deleted = client.delete(path)
    emit(deleted, output=args.output, table=[deleted], columns=("category_id", "unbound_agents"))
    return EXIT_OK


def _cmd_access(args: argparse.Namespace) -> int:
    path = f"/api/v1/agents/{quote(args.agent_id, safe='')}/access"
    with _client(args) as client:
        if args.access_command == "set":
            policy = client.put(path, json={
                "visibility": args.visibility,
                "admins": args.admins,
                "allowed_user_ids": args.allowed_user_ids,
            })
        else:
            policy = client.get(path)
    emit(
        policy, output=args.output, table=[policy],
        columns=("visibility", "created_by", "admins", "allowed_user_ids"),
    )
    return EXIT_OK
