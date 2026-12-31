"""``astrabox model-account`` — link a ChatGPT account or add an Anthropic API key, list them, share one.

``add anthropic`` reads the key from the terminal without echoing it, or from
standard input when that is not a terminal, never from the command line, where
it would stay in the shell's history. The deployment checks the key with
Anthropic before it keeps it.

OpenAI's "Sign in with ChatGPT" sends the browser back to an HTTP loopback
address, ``http://127.0.0.1:<port>/auth/callback``. That address reaches the
computer running the browser, not the AstraBox server, so ``login`` runs the
listener here: it binds a free port on ``127.0.0.1`` before anything opens the
browser, asks the deployment to start a sign-in for that address, opens the
sign-in page, and hands the redirect's query to the deployment, which exchanges
the code and keeps the tokens. No token reaches this machine.

``share`` and ``unshare`` give an account to the deployment's team pool, or take
it back: a shared account may be spent by other members' conversations once
their own accounts reached their plan usage limit.
"""

from __future__ import annotations

import getpass
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from astrabox.cli.client import ApiClient, as_items, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.inputs import build_params, read_secret_source, require_confirmation
from astrabox.cli.output import EXIT_FAILED, EXIT_OK, EXIT_USAGE, CliError, emit

_AUTHORIZATIONS = "/api/v1/me/model-accounts/chatgpt/authorizations"
_DEVICE_AUTHORIZATIONS = "/api/v1/me/model-accounts/chatgpt/device-authorizations"
_ACCOUNTS = "/api/v1/me/model-accounts"
_ANTHROPIC = "/api/v1/me/model-accounts/anthropic"
_BYOK = "/api/v1/me/model-accounts/byok"
_CALLBACK_PATH = "/auth/callback"

#: How long ``login`` waits for the browser to come back. The deployment keeps
#: a started sign-in open for ten minutes.
DEFAULT_LOGIN_TIMEOUT_SECONDS = 600

#: Completing a sign-in makes the deployment call OpenAI's token endpoint and
#: read its signing keys, so its answer can take longer than an ordinary call.
_COMPLETE_TIMEOUT_SECONDS = 120.0

_ACCOUNT_COLUMNS = (
    "label", "vendor", "email", "status", "is_default", "shared", "usage_limited_until",
    "pool_last_used_at", "account_id",
)

_DONE_PAGE = (
    b"<!doctype html><html><head><meta charset=\"utf-8\"><title>AstraBox</title></head>"
    b"<body style=\"font-family: system-ui, sans-serif; margin: 3rem\">"
    b"<h1>AstraBox received the sign-in</h1>"
    b"<p>You can close this tab and return to your terminal.</p></body></html>"
)


def register(subparsers: Any) -> None:
    """Add ``astrabox model-account`` to the top-level parser."""
    group = subparsers.add_parser(
        "model-account",
        help="Link a ChatGPT account or add an Anthropic API key to pay for your model requests.",
        description=(
            "Manage the model accounts of your AstraBox user. A linked ChatGPT "
            "account lets conversations you start spend your ChatGPT plan; an "
            "Anthropic API key lets them spend your Anthropic API usage."
        ),
    )
    commands = group.add_subparsers(dest="model_account_command", required=True)

    login = commands.add_parser(
        "login",
        parents=[connection_flags()],
        help="Sign in to a ChatGPT account in your browser and link it.",
        description=(
            "Open OpenAI's sign-in page in your browser and link the account you "
            "approve. Run this on the computer whose browser signs in: OpenAI "
            "returns the browser to a listener on 127.0.0.1 here."
        ),
    )
    login.add_argument("vendor", choices=["chatgpt"], help="The account's vendor.")
    login.add_argument(
        "--account",
        help="Sign in to this linked account again (its account_id) instead of linking another.",
    )
    login.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_LOGIN_TIMEOUT_SECONDS,
        help="Seconds to wait for the browser to return (default: %(default)s).",
    )
    login.set_defaults(func=_cmd_login)

    device_login = commands.add_parser(
        "device-login",
        parents=[connection_flags()],
        help="Start OpenAI Codex device-code authorization for a ChatGPT account.",
    )
    device_login.add_argument(
        "--account",
        help="Reauthorize this linked ChatGPT account (its account_id).",
    )
    device_login.set_defaults(func=_cmd_device_login)

    device_poll = commands.add_parser(
        "device-poll",
        parents=[connection_flags()],
        help="Poll an active OpenAI Codex device-code authorization.",
    )
    device_poll.add_argument("authorization_id", help="Device authorization ID.")
    device_poll.set_defaults(func=_cmd_device_poll)

    add = commands.add_parser(
        "add",
        parents=[connection_flags()],
        help="Add an Anthropic API key or universal BYOK model account.",
        description=(
            "Read an API key from the terminal (or standard input) and save it as a "
            "model account. Use `anthropic` for an Anthropic key or `byok` for any "
            "OpenAI/Anthropic-compatible provider."
        ),
    )
    add.add_argument("vendor", choices=["anthropic", "byok"], help="The account's vendor.")
    add.add_argument("--provider", help="Provider name (required for byok, e.g. openai, deepseek).")
    add.add_argument("--base-url", help="Custom API base URL (optional for byok).")
    add.add_argument("--model", action="append", dest="models", help="Model ID to register (repeatable, byok).")
    add.add_argument("--api-key-file", help="Path to file containing the API key (or - for stdin).")
    add.add_argument("--label", help="How the account is named (default: after the key's last characters).")
    add.add_argument(
        "--account",
        help="Replace the key of this Anthropic API key account (its account_id).",
    )
    add.add_argument("--default", dest="is_default", action="store_true", default=None, help="Set as default account.")
    add.set_defaults(func=_cmd_add)

    listing = commands.add_parser(
        "list",
        parents=[connection_flags()],
        help="List your linked model accounts.",
        description="List the model accounts linked to your AstraBox user.",
    )
    listing.set_defaults(func=_cmd_list)

    share = commands.add_parser(
        "share",
        parents=[connection_flags()],
        help="Share a ChatGPT account with your team's pool.",
        description=(
            "Let other members' conversations spend this account's ChatGPT plan once "
            "their own accounts reached their plan usage limit. The deployment's team "
            "pool must be on (ASTRABOX_MODEL_ACCOUNT_POOL_ENABLED). `list` shows when "
            "the pool last used the account."
        ),
    )
    share.add_argument("account_id", help="The ChatGPT account to share; an Anthropic API key cannot be.")
    share.set_defaults(func=_cmd_share, shared=True)

    unshare = commands.add_parser(
        "unshare",
        parents=[connection_flags()],
        help="Stop sharing an account with your team's pool.",
        description=(
            "Take an account back from the team pool: other members' conversations stop "
            "spending it from their next response."
        ),
    )
    unshare.add_argument("account_id", help="The account to stop sharing.")
    unshare.set_defaults(func=_cmd_share, shared=False)

    update = commands.add_parser(
        "update",
        parents=[connection_flags()],
        help="Update a linked model account's label, default status, sharing, or API key.",
    )
    update.add_argument("account_id", help="Model account ID.")
    update.add_argument("--label", help="New display label.")
    def_group = update.add_mutually_exclusive_group()
    def_group.add_argument("--default", dest="is_default", action="store_true", default=None)
    def_group.add_argument("--no-default", dest="is_default", action="store_false")
    sh_group = update.add_mutually_exclusive_group()
    sh_group.add_argument("--shared", dest="shared", action="store_true", default=None)
    sh_group.add_argument("--unshared", dest="shared", action="store_false")
    update.add_argument(
        "--api-key-file",
        metavar="PATH",
        help="Read replacement API key from file or - for stdin.",
    )
    update.set_defaults(func=_cmd_update)

    delete = commands.add_parser(
        "delete",
        parents=[connection_flags()],
        help="Delete a linked model account.",
    )
    delete.add_argument("account_id", help="Model account ID.")
    delete.add_argument("--yes", action="store_true", help="Confirm account deletion.")
    delete.set_defaults(func=_cmd_delete)

    models = commands.add_parser(
        "models",
        parents=[connection_flags()],
        help="List models available on a linked model account.",
    )
    models.add_argument("account_id", help="Model account ID.")
    models.add_argument("--vendor", help="Optional vendor filter.")
    models.set_defaults(func=_cmd_models)

    pool = commands.add_parser(
        "team-pool",
        parents=[connection_flags()],
        help="Inspect the organization's shared model account pool.",
    )
    pool.set_defaults(func=_cmd_team_pool)


class _Callback:
    """The first redirect that carries the sign-in's state, once the state is known."""

    def __init__(self) -> None:
        self.state = ""
        self.query: dict[str, str] = {}
        self.arrived = threading.Event()


def _handler(callback: _Callback) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server's method name
            parts = urlsplit(self.path)
            query = {name: values[0] for name, values in parse_qs(parts.query).items()}
            # A request without this sign-in's state is not OpenAI's redirect;
            # forwarding it would use the sign-in up.
            if (
                parts.path != _CALLBACK_PATH
                or not callback.state
                or query.get("state") != callback.state
            ):
                self.send_error(404)
                return
            if not callback.arrived.is_set():
                callback.query = query
                callback.arrived.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(_DONE_PAGE)))
            self.end_headers()
            self.wfile.write(_DONE_PAGE)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - signature
            # The default writes each request line to stderr, and the redirect's
            # line carries the authorization code.
            return

    return Handler


def _cmd_login(args: Any) -> int:
    """Handle ``astrabox model-account login chatgpt``."""
    endpoint = resolve_endpoint(endpoint=args.endpoint, token=args.token)
    callback = _Callback()
    # The listener runs before the sign-in starts, so the browser can never
    # come back to a closed port.
    server = HTTPServer(("127.0.0.1", 0), _handler(callback))
    listener = threading.Thread(target=server.serve_forever, daemon=True)
    listener.start()
    try:
        redirect_uri = f"http://127.0.0.1:{server.server_address[1]}{_CALLBACK_PATH}"
        body: dict[str, Any] = {"redirect_uri": redirect_uri}
        if args.account:
            body["account_id"] = args.account
        with ApiClient(endpoint, timeout=_COMPLETE_TIMEOUT_SECONDS) as client:
            started = client.post(_AUTHORIZATIONS, json=body)
            authorize_url = str(started["authorize_url"])
            callback.state = parse_qs(urlsplit(authorize_url).query).get("state", [""])[0]
            print(
                "Opening the ChatGPT sign-in in your browser. If it does not open, "
                f"visit:\n\n  {authorize_url}\n",
                file=sys.stderr,
            )
            webbrowser.open(authorize_url)
            if not callback.arrived.wait(timeout=args.timeout):
                raise CliError(
                    f"the browser did not return to {redirect_uri} within {args.timeout}s; "
                    "run the command again",
                    exit_code=EXIT_FAILED,
                )
            query = callback.query
            completion = {
                name: query[name] for name in ("code", "client_id", "error") if query.get(name)
            }
            account = client.post(
                f"{_AUTHORIZATIONS}/{started['authorization_id']}/callback",
                json={"state": query["state"], **completion},
            )
    finally:
        server.shutdown()
        server.server_close()
    emit(account, output=args.output, table=[account], columns=_ACCOUNT_COLUMNS)
    return EXIT_OK


def _cmd_share(args: Any) -> int:
    """Handle ``astrabox model-account share`` and ``unshare``."""
    with ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token)) as client:
        account = client.patch(f"{_ACCOUNTS}/{args.account_id}", json={"shared": args.shared})
    emit(account, output=args.output, table=[account], columns=_ACCOUNT_COLUMNS)
    return EXIT_OK


def _read_api_key() -> str:
    """The key from a prompt that does not echo it, or the first line of a piped stdin."""
    if sys.stdin.isatty():
        key = getpass.getpass("Anthropic API key: ")
    else:
        key = sys.stdin.readline()
    key = key.strip()
    if not key:
        raise CliError("no Anthropic API key was given", exit_code=EXIT_FAILED)
    return key


def _cmd_add(args: Any) -> int:
    """Handle ``astrabox model-account add anthropic`` and ``add byok``."""
    endpoint = resolve_endpoint(endpoint=args.endpoint, token=args.token)
    key = (
        read_secret_source(args.api_key_file, label="API key")
        if args.api_key_file
        else _read_api_key()
    )
    if args.vendor == "byok":
        if not args.provider:
            raise CliError("--provider is required for byok", exit_code=EXIT_USAGE)
        body: dict[str, Any] = {"provider": args.provider, "api_key": key}
        if args.base_url:
            body["base_url"] = args.base_url
        if args.models:
            body["models"] = list(args.models)
        if args.label:
            body["label"] = args.label
        if args.is_default is not None:
            body["is_default"] = args.is_default
        with ApiClient(endpoint) as client:
            account = client.post(_BYOK, json=body)
        emit(account, output=args.output, table=[account], columns=_ACCOUNT_COLUMNS)
        return EXIT_OK

    body = {"api_key": key}
    if args.label:
        body["label"] = args.label
    with ApiClient(endpoint) as client:
        if args.account:
            account = client.patch(f"{_ACCOUNTS}/{args.account}", json=body)
        else:
            account = client.post(_ANTHROPIC, json=body)
    emit(account, output=args.output, table=[account], columns=_ACCOUNT_COLUMNS)
    return EXIT_OK


def _cmd_device_login(args: Any) -> int:
    """Handle ``astrabox model-account device-login``."""
    body: dict[str, Any] = {}
    if args.account:
        body["account_id"] = args.account
    with ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token)) as client:
        payload = client.post(_DEVICE_AUTHORIZATIONS, json=body)
    rows = [payload] if isinstance(payload, dict) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_device_poll(args: Any) -> int:
    """Handle ``astrabox model-account device-poll``."""
    auth_id = quote(args.authorization_id, safe="")
    with ApiClient(
        resolve_endpoint(endpoint=args.endpoint, token=args.token),
        timeout=_COMPLETE_TIMEOUT_SECONDS,
    ) as client:
        payload = client.post(f"{_DEVICE_AUTHORIZATIONS}/{auth_id}/poll")
    rows = [payload] if isinstance(payload, dict) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_list(args: Any) -> int:
    """Handle ``astrabox model-account list``."""
    with ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token)) as client:
        accounts = as_items(client.get(_ACCOUNTS))
    emit(accounts, output=args.output, table=accounts, columns=_ACCOUNT_COLUMNS)
    return EXIT_OK


def _cmd_update(args: Any) -> int:
    """Handle ``astrabox model-account update``."""
    body: dict[str, Any] = {}
    if args.label is not None:
        body["label"] = args.label
    if args.is_default is not None:
        body["is_default"] = args.is_default
    if args.shared is not None:
        body["shared"] = args.shared
    if args.api_key_file is not None:
        body["api_key"] = read_secret_source(args.api_key_file, label="API key")
    if not body:
        raise CliError("no model-account update fields specified", exit_code=EXIT_USAGE)
    with ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token)) as client:
        account = client.patch(f"{_ACCOUNTS}/{quote(args.account_id, safe='')}", json=body)
    emit(account, output=args.output, table=[account], columns=_ACCOUNT_COLUMNS)
    return EXIT_OK


def _cmd_delete(args: Any) -> int:
    """Handle ``astrabox model-account delete``."""
    require_confirmation(args.yes, action=f"delete model account {args.account_id!r}")
    with ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token)) as client:
        deleted = client.delete(f"{_ACCOUNTS}/{quote(args.account_id, safe='')}")
    rows = [deleted] if isinstance(deleted, dict) else []
    emit(deleted, output=args.output, table=rows)
    return EXIT_OK


def _cmd_models(args: Any) -> int:
    """Handle ``astrabox model-account models``."""
    params = build_params({"vendor": args.vendor})
    with ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token)) as client:
        payload = client.get(
            f"{_ACCOUNTS}/{quote(args.account_id, safe='')}/models",
            params=params or None,
        )
    items = as_items(payload)
    emit(payload, output=args.output, table=items)
    return EXIT_OK


def _cmd_team_pool(args: Any) -> int:
    """Handle ``astrabox model-account team-pool``."""
    with ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token)) as client:
        payload = client.get(f"{_ACCOUNTS}/team-pool")
    items = as_items(payload)
    emit(payload, output=args.output, table=items)
    return EXIT_OK


__all__ = ["register"]
