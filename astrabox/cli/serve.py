"""The operator subcommands: ``astrabox serve`` and the deployment checks.

These run against the deployment from the inside — ``serve`` boots the FastAPI
application (:func:`astrabox.api.app.create_app`) under uvicorn on ``:8000`` by
default, and the verification commands exercise a live deployment through the
same configured provider path. The container image's ENTRYPOINT is ``astrabox``
and its CMD is ``serve``, so ``docker run <image>`` lands here.

The client subcommands that configure a *running* deployment over HTTP live in
:mod:`astrabox.cli.resources`; :func:`astrabox.cli.main` assembles both halves
into one parser.

Identity defaults to no-auth (``ASTRABOX_WEB_IDENTITY``) and secrets come from
env vars; the handler parses args and hands off to ``uvicorn.run``.

Design notes
------------
* ``--host``/``--port`` default from ``ASTRABOX_HOST``/``ASTRABOX_PORT`` (set
  by containers/server/Dockerfile), with an explicit CLI flag taking
  precedence over the env var. The literal default is ``127.0.0.1:8000`` —
  loopback, since the default identity mode asserts no authentication.
* uvicorn is given the app as the import string
  ``"astrabox.api.app:create_app"`` with ``factory=True`` rather than a
  pre-built instance, so it owns process/worker lifecycle and ``--reload``
  works in development.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
from pathlib import Path
from types import FrameType
from typing import Any

#: Import string for uvicorn's factory mode. Kept as a constant so there is a
#: single source of truth shared by `astrabox serve` and any external
#: `uvicorn astrabox.api.app:create_app --factory` invocation.
APP_FACTORY = "astrabox.api.app:create_app"

# Loopback by default: the default identity mode asserts no authentication and
# the Docker socket is root-equivalent, so a wide bind would expose the admin
# surface to the LAN.
# Set ASTRABOX_HOST=0.0.0.0 explicitly to bind all interfaces (the server
# container does this, since it is namespace-isolated and the host-side
# `-p 127.0.0.1:...:8000` publish is what limits exposure there).
_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8000


def register(subparsers: Any) -> None:
    """Add the operator subcommands to the top-level ``astrabox`` parser."""
    serve = subparsers.add_parser(
        "serve",
        help="Run the AstraBox API server (uvicorn).",
        description="Boot the FastAPI application under uvicorn.",
    )
    serve.add_argument(
        "--host",
        default=os.environ.get("ASTRABOX_HOST", _DEFAULT_HOST),
        help="Bind address (default: $ASTRABOX_HOST or %(default)s).",
    )
    serve.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("ASTRABOX_PORT", _DEFAULT_PORT)),
        help="Bind port (default: $ASTRABOX_PORT or %(default)s).",
    )
    serve.add_argument(
        "--a2a-grpc-config",
        metavar="PATH",
        help="Enable the A2A TLS listener from this TOML file. Overrides ASTRABOX_A2A_GRPC_CONFIG.",
    )
    serve.add_argument(
        "--a2a-push-url",
        action="append",
        metavar="HTTPS_URL",
        help="Allow an exact A2A callback URL. Repeat for each destination. Replaces ASTRABOX_A2A_PUSH_URLS.",
    )
    serve.add_argument(
        "--channel-file-max-bytes",
        type=int,
        metavar="BYTES",
        help=(
            "Limit ordinary incoming channel files, including quoted history "
            "(default: $ASTRABOX_CHANNEL_FILE_MAX_BYTES or 25 MiB, maximum 250 MiB)."
        ),
    )
    serve.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload on code changes (development only).",
    )
    serve.add_argument(
        "--log-level",
        default=os.environ.get("ASTRABOX_LOG_LEVEL", "info"),
        help="uvicorn log level (default: $ASTRABOX_LOG_LEVEL or %(default)s).",
    )
    serve.set_defaults(func=_cmd_serve)

    snapshots = subparsers.add_parser(
        "verify-opensandbox-snapshots",
        help="Prove that pause and resume preserve a sandbox file.",
        description=(
            "Create a real sandbox, write a marker, pause it, resume the same "
            "sandbox, read the marker, and remove the test sandbox."
        ),
    )
    snapshots.add_argument(
        "--image",
        help="Sandbox image override (default: $ASTRABOX_AGENT_IMAGE).",
    )
    snapshots.add_argument(
        "--lifecycle-base-url",
        help=(
            "OpenSandbox lifecycle API override. Pass the bundled server's "
            "loopback URL when running through docker/kubectl exec."
        ),
    )
    snapshots.add_argument(
        "--timeout-seconds",
        type=int,
        default=720,
        help="Whole verification deadline, 1-720 seconds (default: %(default)s).",
    )
    snapshots.add_argument(
        "--json-out",
        type=Path,
        help="Write non-secret JSON evidence atomically instead of stdout.",
    )
    snapshots.set_defaults(func=_cmd_verify_opensandbox_snapshots)


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _guard_unauthenticated_bind(host: str) -> None:
    """Refuse to serve an unauthenticated deployment on a non-loopback bind.

    The default identity mode is ``local`` — no auth — and the deployment
    mounts a root-equivalent Docker socket. A public bind would expose remote
    root-equivalent control, so this combination fails during startup.

    Inside a container the bind address proves nothing (0.0.0.0 in-container
    with a loopback-published port is the safe compose default), so there the
    guard degrades to one CRITICAL log line. ``ASTRABOX_ALLOW_UNAUTHENTICATED_BIND=1``
    is the explicit operator override for either case.
    """
    identity = str(os.environ.get("ASTRABOX_WEB_IDENTITY", "") or "").strip().lower()
    if identity not in ("", "local"):
        return
    if str(host or "").strip().lower() in _LOOPBACK_HOSTS:
        return
    if str(os.environ.get("ASTRABOX_ALLOW_UNAUTHENTICATED_BIND", "")).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return
    message = (
        f"refusing to bind {host!r} with no authentication configured: the default "
        "deployment has no API auth and drives a root-equivalent Docker socket. "
        "Configure an identity resolver (ASTRABOX_WEB_IDENTITY=oidc / trusted_header "
        "/ jwt), bind to 127.0.0.1, or set ASTRABOX_ALLOW_UNAUTHENTICATED_BIND=1 "
        "if this network is genuinely private."
    )
    if os.path.exists("/.dockerenv"):
        # In-container: the published port, not the bind, decides exposure —
        # warn as loudly as a log can and let the operator's publish choice stand.
        from astrabox.common.logger.logger_factory import get_logger

        get_logger(__name__).critical("%s (in-container bind: not refusing)", message)
        return
    raise SystemExit(f"astrabox serve: {message}")


def _cmd_serve(args: argparse.Namespace) -> int:
    """Handle ``astrabox serve`` — start uvicorn on the FastAPI factory.

    ``uvicorn`` is imported lazily (inside the handler) so that merely importing
    this module — e.g. for ``astrabox --help`` or in tests — does not pull the
    ASGI server stack. ``factory=True`` tells uvicorn that ``APP_FACTORY``
    resolves to a callable returning the app, matching
    :func:`astrabox.api.app.create_app`.
    """
    _guard_unauthenticated_bind(args.host)
    if args.a2a_grpc_config is not None:
        from astrabox.config.settings import get_settings

        os.environ["ASTRABOX_A2A_GRPC_CONFIG"] = args.a2a_grpc_config
        get_settings.cache_clear()
    if args.a2a_push_url is not None:
        from astrabox.config.settings import get_settings

        os.environ["ASTRABOX_A2A_PUSH_URLS"] = ",".join(args.a2a_push_url)
        get_settings.cache_clear()
    if args.channel_file_max_bytes is not None:
        from astrabox.config.settings import MAX_CHANNEL_MESSAGE_BYTES, get_settings

        if not 1 <= args.channel_file_max_bytes <= MAX_CHANNEL_MESSAGE_BYTES:
            raise SystemExit(f"--channel-file-max-bytes must be between 1 and {MAX_CHANNEL_MESSAGE_BYTES}")
        os.environ["ASTRABOX_CHANNEL_FILE_MAX_BYTES"] = str(args.channel_file_max_bytes)
        get_settings.cache_clear()
    return _serve_until_stopped(
        APP_FACTORY,
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=args.log_level,
        factory=True,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )


#: Seconds uvicorn waits for open requests after a stop signal before it cancels
#: them and runs the application's shutdown. Without a bound uvicorn 0.52.4 waits
#: for every connection whose response has not completed (``Server.shutdown``),
#: and a session event stream completes only when its client leaves, so one open
#: console tab would hold back the drain, the scheduler teardown and the
#: prepared-capacity lock release until the container was killed. A cancelled
#: stream reconnects to another replica or to this one after restart.
GRACEFUL_SHUTDOWN_SECONDS = 3

#: The signals uvicorn turns into a graceful shutdown (``uvicorn.server.HANDLED_SIGNALS``
#: on Linux).
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)


def _stop_requested(_signal_number: int, _frame: FrameType | None) -> None:
    """End the process as a requested stop: status 0."""
    raise SystemExit(0)


def _serve_until_stopped(app: Any, **uvicorn_kwargs: Any) -> int:
    """Run uvicorn; a stop signal it shuts down on ends the process with status 0.

    uvicorn handles SIGTERM and SIGINT with a graceful shutdown, then restores
    the handlers installed before it started and raises the captured signal
    again (``Server.capture_signals`` in uvicorn 0.52.4), so that the program
    embedding it decides what the signal means once the server is down. Under
    Python's default handler that re-raise kills the process with the signal:
    a ``docker stop`` that shut down cleanly reported status 143 from ``tini``,
    or 241 once the entry point passed on the negative child status. This
    installs the handler uvicorn restores, and it ends the process with status
    0: the stop was requested and completed. A signal that arrives before
    uvicorn has installed its own handlers ends the process at once, as the
    default handler would, also as a requested stop. A failed startup or a
    crash still exits non-zero.
    """
    import uvicorn

    previous = {number: signal.signal(number, _stop_requested) for number in _STOP_SIGNALS}
    try:
        uvicorn.run(app, **uvicorn_kwargs)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return 0


def _cmd_verify_opensandbox_snapshots(args: argparse.Namespace) -> int:
    """Run the live OpenSandbox snapshot acceptance check."""
    from astrabox.deploy.opensandbox_snapshot_check import (
        verify_opensandbox_snapshots,
    )

    result = asyncio.run(
        verify_opensandbox_snapshots(
            image=args.image,
            lifecycle_base_url=args.lifecycle_base_url,
            timeout_seconds=args.timeout_seconds,
        )
    )
    payload = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.json_out is None:
        print(payload, end="")
        return 0
    path = Path(args.json_out)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(path)
    return 0
