"""Credential Vault administration and Agent/Assistant Vault bindings CLI."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import yaml

from astrabox.cli.client import ApiClient, as_items, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.output import EXIT_OK, EXIT_USAGE, CliError, emit

_VAULTS_ADMIN = "/api/v1/admin/vaults"
_VAULT_COLUMNS = ("display_name", "vault_id", "archived_at", "updated_at")
_CREDENTIAL_COLUMNS = ("credential_id", "display_name", "auth_type", "archived_at", "updated_at")
_BINDING_COLUMNS = ("target_type", "target_name", "target_id", "vault_ids")


def register(subparsers: Any) -> None:
    """Add ``astrabox vault`` commands to the top-level parser."""
    command = subparsers.add_parser(
        "vault",
        help="Manage Credential Vaults and write-only credentials.",
        description=(
            "Create, inspect, archive, and delete organization Credential Vaults "
            "and their write-only credentials. Secret payloads are read only from "
            "-f/--file or stdin (-f -), never from command-line arguments."
        ),
    )
    commands = command.add_subparsers(dest="vault_command", required=True)
    common = connection_flags()

    listing = commands.add_parser("list", parents=[common], help="List organization Vaults.")
    listing.set_defaults(func=_cmd_vault_list)

    get = commands.add_parser("get", parents=[common], help="Inspect one Vault and its credentials.")
    get.add_argument("vault_id", help="Vault ID from astrabox vault list.")
    get.set_defaults(func=_cmd_vault_get)

    create = commands.add_parser("create", parents=[common], help="Create a Credential Vault.")
    create.add_argument("display_name", help="Human-readable Vault name.")
    create.add_argument(
        "--metadata-file",
        metavar="PATH",
        help="Optional JSON/YAML file (or '-' for stdin) with Vault metadata mapping.",
    )
    create.set_defaults(func=_cmd_vault_create)

    archive = commands.add_parser("archive", parents=[common], help="Archive a Vault and purge its secrets.")
    archive.add_argument("vault_id", help="Vault ID.")
    archive.set_defaults(func=_cmd_vault_archive)

    delete = commands.add_parser("delete", parents=[common], help="Delete an unused Vault.")
    delete.add_argument("vault_id", help="Vault ID.")
    delete.add_argument(
        "--yes",
        action="store_true",
        required=True,
        help="Required acknowledgement that this permanently removes the Vault.",
    )
    delete.set_defaults(func=_cmd_vault_delete)

    bindings = commands.add_parser(
        "bindings", parents=[common], help="List Agents and Assistants currently bound to a Vault."
    )
    bindings.add_argument("vault_id", help="Vault ID.")
    bindings.set_defaults(func=_cmd_vault_bindings)

    credential = commands.add_parser(
        "credential",
        help="Manage write-only credentials inside a Vault.",
    )
    cred_commands = credential.add_subparsers(dest="vault_credential_command", required=True)

    cred_list = cred_commands.add_parser("list", parents=[common], help="List credentials in a Vault.")
    cred_list.add_argument("vault_id", help="Vault ID.")
    cred_list.set_defaults(func=_cmd_cred_list)

    cred_create = cred_commands.add_parser(
        "create",
        parents=[common],
        help="Add a write-only credential from a file or stdin.",
    )
    cred_create.add_argument("vault_id", help="Vault ID.")
    cred_create.add_argument(
        "-f",
        "--file",
        required=True,
        metavar="PATH",
        help="JSON/YAML file (or '-' for stdin) containing the auth object or {auth, display_name}.",
    )
    cred_create.add_argument("--display-name", help="Optional display name for this credential.")
    cred_create.set_defaults(func=_cmd_cred_create)

    cred_update = cred_commands.add_parser(
        "update",
        parents=[common],
        help="Rotate secrets or update metadata for an existing credential.",
    )
    cred_update.add_argument("vault_id", help="Vault ID.")
    cred_update.add_argument("credential_id", help="Credential ID.")
    cred_update.add_argument(
        "-f",
        "--file",
        metavar="PATH",
        help="JSON/YAML file (or '-' for stdin) containing the auth update or {auth, display_name}.",
    )
    cred_update.add_argument("--display-name", help="Updated display name for this credential.")
    cred_update.set_defaults(func=_cmd_cred_update)

    cred_archive = cred_commands.add_parser(
        "archive",
        parents=[common],
        help="Archive a credential and purge its stored secret.",
    )
    cred_archive.add_argument("vault_id", help="Vault ID.")
    cred_archive.add_argument("credential_id", help="Credential ID.")
    cred_archive.set_defaults(func=_cmd_cred_archive)

    cred_delete = cred_commands.add_parser(
        "delete",
        parents=[common],
        help="Permanently delete a credential.",
    )
    cred_delete.add_argument("vault_id", help="Vault ID.")
    cred_delete.add_argument("credential_id", help="Credential ID.")
    cred_delete.add_argument(
        "--yes",
        action="store_true",
        required=True,
        help="Required acknowledgement that this permanently removes the credential.",
    )
    cred_delete.set_defaults(func=_cmd_cred_delete)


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


def _client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token))


def _vault_path(vault_id: str) -> str:
    return f"{_VAULTS_ADMIN}/{quote(vault_id, safe='')}"


def _credential_path(vault_id: str, credential_id: str) -> str:
    return f"{_vault_path(vault_id)}/credentials/{quote(credential_id, safe='')}"


def _credential_row(item: Mapping[str, Any]) -> dict[str, Any]:
    row = dict(item)
    auth = item.get("auth")
    row["auth_type"] = auth.get("type") if isinstance(auth, Mapping) else None
    return row


def _read_mapping_payload(source: str, *, label: str) -> dict[str, Any]:
    """Read a JSON/YAML mapping from a file or stdin without echoing raw values on error."""
    source_label = "stdin" if source == "-" else source
    try:
        raw_text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(f"cannot read {source_label}: {exc.strerror}", exit_code=EXIT_USAGE) from None
    try:
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError:
        raise CliError(
            f"{label} from {source_label} is not valid JSON/YAML", exit_code=EXIT_USAGE
        ) from None
    if not isinstance(parsed, Mapping):
        raise CliError(f"{label} from {source_label} must be a mapping", exit_code=EXIT_USAGE)
    return dict(parsed)


def _read_credential_payload(source: str) -> tuple[dict[str, Any], str | None]:
    """Parse a direct ``auth`` mapping or ``{auth, display_name}`` wrapper safely."""
    source_label = "stdin" if source == "-" else source
    parsed = _read_mapping_payload(source, label="credential payload")
    if "auth" in parsed and "type" not in parsed:
        extra = set(parsed.keys()) - {"auth", "display_name"}
        if extra:
            names = ", ".join(sorted(str(key) for key in extra))
            raise CliError(
                f"credential payload from {source_label} has unsupported keys: {names}",
                exit_code=EXIT_USAGE,
            )
        auth = parsed.get("auth")
        wrapper_display_name = parsed.get("display_name")
        if wrapper_display_name is not None and not isinstance(wrapper_display_name, str):
            raise CliError(
                f"credential payload display_name from {source_label} must be a string",
                exit_code=EXIT_USAGE,
            )
    else:
        auth = parsed
        wrapper_display_name = None

    if not isinstance(auth, Mapping) or not auth:
        raise CliError(
            f"credential auth payload from {source_label} must be a non-empty mapping",
            exit_code=EXIT_USAGE,
        )
    return dict(auth), wrapper_display_name


def _cmd_vault_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        catalog = client.get(_VAULTS_ADMIN)
    emit(catalog, output=args.output, table=as_items(catalog), columns=_VAULT_COLUMNS)
    return EXIT_OK


def _cmd_vault_get(args: argparse.Namespace) -> int:
    with _client(args) as client:
        vault = client.get(_vault_path(args.vault_id))
    emit(vault, output=args.output, table=[vault], columns=_VAULT_COLUMNS)
    return EXIT_OK


def _cmd_vault_create(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {"display_name": args.display_name}
    if args.metadata_file is not None:
        body["metadata"] = _read_mapping_payload(args.metadata_file, label="vault metadata")
    with _client(args) as client:
        vault = client.post(_VAULTS_ADMIN, json=body)
    emit(vault, output=args.output, table=[vault], columns=_VAULT_COLUMNS)
    return EXIT_OK


def _cmd_vault_archive(args: argparse.Namespace) -> int:
    with _client(args) as client:
        vault = client.post(f"{_vault_path(args.vault_id)}/archive")
    emit(vault, output=args.output, table=[vault], columns=_VAULT_COLUMNS)
    return EXIT_OK


def _cmd_vault_delete(args: argparse.Namespace) -> int:
    with _client(args) as client:
        client.delete(_vault_path(args.vault_id))
    result = {"vault_id": args.vault_id, "deleted": True}
    emit(result, output=args.output, table=[result], columns=("vault_id", "deleted"))
    return EXIT_OK


def _cmd_vault_bindings(args: argparse.Namespace) -> int:
    with _client(args) as client:
        bindings = client.get(f"{_vault_path(args.vault_id)}/bindings")
    emit(bindings, output=args.output, table=as_items(bindings), columns=_BINDING_COLUMNS)
    return EXIT_OK


def _cmd_cred_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"{_vault_path(args.vault_id)}/credentials")
    rows = [_credential_row(item) for item in as_items(payload)]
    emit(payload, output=args.output, table=rows, columns=_CREDENTIAL_COLUMNS)
    return EXIT_OK


def _cmd_cred_create(args: argparse.Namespace) -> int:
    auth, wrapper_display_name = _read_credential_payload(args.file)
    display_name = args.display_name if args.display_name is not None else wrapper_display_name
    body: dict[str, Any] = {"auth": auth}
    if display_name is not None:
        body["display_name"] = display_name
    with _client(args) as client:
        credential = client.post(f"{_vault_path(args.vault_id)}/credentials", json=body)
    emit(
        credential,
        output=args.output,
        table=[_credential_row(credential)],
        columns=_CREDENTIAL_COLUMNS,
    )
    return EXIT_OK


def _cmd_cred_update(args: argparse.Namespace) -> int:
    if args.file is None and args.display_name is None:
        raise CliError("supply -f/--file or --display-name", exit_code=EXIT_USAGE)
    body: dict[str, Any] = {}
    if args.file is not None:
        auth, wrapper_display_name = _read_credential_payload(args.file)
        body["auth"] = auth
        if args.display_name is not None:
            body["display_name"] = args.display_name
        elif wrapper_display_name is not None:
            body["display_name"] = wrapper_display_name
    else:
        body["display_name"] = args.display_name
    with _client(args) as client:
        credential = client.patch(_credential_path(args.vault_id, args.credential_id), json=body)
    emit(
        credential,
        output=args.output,
        table=[_credential_row(credential)],
        columns=_CREDENTIAL_COLUMNS,
    )
    return EXIT_OK


def _cmd_cred_archive(args: argparse.Namespace) -> int:
    with _client(args) as client:
        credential = client.post(f"{_credential_path(args.vault_id, args.credential_id)}/archive")
    emit(
        credential,
        output=args.output,
        table=[_credential_row(credential)],
        columns=_CREDENTIAL_COLUMNS,
    )
    return EXIT_OK


def _cmd_cred_delete(args: argparse.Namespace) -> int:
    with _client(args) as client:
        client.delete(_credential_path(args.vault_id, args.credential_id))
    result = {
        "vault_id": args.vault_id,
        "credential_id": args.credential_id,
        "deleted": True,
    }
    emit(
        result,
        output=args.output,
        table=[result],
        columns=("vault_id", "credential_id", "deleted"),
    )
    return EXIT_OK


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
