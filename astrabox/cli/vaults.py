"""The shared CLI for an Agent's or Assistant's Credential Vault bindings."""

from __future__ import annotations

import argparse
from typing import Any, Literal
from urllib.parse import quote

from astrabox.cli.client import ApiClient, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.output import EXIT_OK, emit


def register_bindings(commands: Any, *, target: Literal["agent", "assistant"]) -> None:
    """Add the Vault binding commands to the given resource's command group."""
    kind = target.capitalize()
    vaults = commands.add_parser("vaults", help=f"Read or replace an {kind}'s Vault bindings.")
    vaults.set_defaults(func=_cmd_binding, vault_target=target)
    bindings = vaults.add_subparsers(dest="vaults_command", required=True)
    common = connection_flags()

    show = bindings.add_parser("show", parents=[common], help="Show the current binding.")
    show.add_argument("target_id", help=f"{kind} ID.")

    update = bindings.add_parser("set", parents=[common], help="Replace the ordered binding.")
    update.add_argument("target_id", help=f"{kind} ID.")
    update.add_argument(
        "--vault-ids", nargs="*", required=True, metavar="VAULT_ID",
        help="Ordered IDs from astrabox get vaults. Supply the flag alone to clear the binding.",
    )


def _cmd_binding(args: argparse.Namespace) -> int:
    endpoint = resolve_endpoint(endpoint=args.endpoint, token=args.token)
    target_id = quote(args.target_id, safe="")
    path = f"/api/v1/admin/{args.vault_target}s/{target_id}/credential-vaults"
    with ApiClient(endpoint) as client:
        if args.vaults_command == "set":
            binding = client.put(path, json={"vault_ids": args.vault_ids})
        else:
            binding = client.get(path)
    emit(binding, output=args.output, table=[binding], columns=("target_id", "vault_ids"))
    return EXIT_OK
