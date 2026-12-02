"""Manage the Agent catalog, access policies and Credential Vault bindings."""

from __future__ import annotations

import argparse
from typing import Any
from urllib.parse import quote

from astrabox.cli.client import ApiClient, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.output import EXIT_OK, emit


def register(subparsers: Any) -> None:
    """Add the Agent management commands to the top-level parser."""
    command = subparsers.add_parser(
        "agent", help="Manage Agent categories, access and Credential Vault bindings."
    )
    commands = command.add_subparsers(dest="agent_command", required=True)
    common = connection_flags()

    category = commands.add_parser("category", help="Create a catalog category.")
    categories = category.add_subparsers(dest="category_command", required=True)
    create = categories.add_parser("create", parents=[common], help="Create an Agent category.")
    create.add_argument("name", help="The category's display name.")
    create.set_defaults(func=_cmd_create_category)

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

    vaults = commands.add_parser("vaults", help="Read or replace an Agent's Vault bindings.")
    bindings = vaults.add_subparsers(dest="vaults_command", required=True)
    show_vaults = bindings.add_parser("show", parents=[common], help="Show the current binding.")
    show_vaults.add_argument("agent_id", help="Agent ID from astrabox get agents.")
    show_vaults.set_defaults(func=_cmd_vaults)

    set_vaults = bindings.add_parser("set", parents=[common], help="Replace the ordered binding.")
    set_vaults.add_argument("agent_id", help="Agent ID from astrabox get agents.")
    set_vaults.add_argument(
        "--vault-ids", nargs="*", required=True, metavar="VAULT_ID",
        help="Ordered IDs from astrabox get vaults. Supply the flag alone to clear the binding.",
    )
    set_vaults.set_defaults(func=_cmd_vaults)


def _client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token))


def _cmd_create_category(args: argparse.Namespace) -> int:
    with _client(args) as client:
        category = client.post("/api/v1/admin/agent-categories", json={"name": args.name})
    emit(category, output=args.output, table=[category], columns=("name", "category_id", "position"))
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


def _cmd_vaults(args: argparse.Namespace) -> int:
    path = f"/api/v1/admin/agents/{quote(args.agent_id, safe='')}/credential-vaults"
    with _client(args) as client:
        if args.vaults_command == "set":
            binding = client.put(path, json={"vault_ids": args.vault_ids})
        else:
            binding = client.get(path)
    emit(binding, output=args.output, table=[binding], columns=("target_id", "vault_ids"))
    return EXIT_OK
