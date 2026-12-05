"""Manage the Agent catalog, access policies and Credential Vault bindings."""

from __future__ import annotations

import argparse
from typing import Any
from urllib.parse import quote

from astrabox.cli.client import ApiClient, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.output import EXIT_OK, emit
from astrabox.cli.vaults import register_bindings

_CATEGORY_ADMIN = "/api/v1/admin/agent-categories"
_CATEGORY_COLUMNS = ("name", "category_id", "position")


def register(subparsers: Any) -> None:
    """Add the Agent management commands to the top-level parser."""
    command = subparsers.add_parser(
        "agent", help="Manage Agent categories, access and Credential Vault bindings."
    )
    commands = command.add_subparsers(dest="agent_command", required=True)
    common = connection_flags()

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
