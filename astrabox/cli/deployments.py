"""``astrabox deployment`` and ``astrabox schedule`` — webhooks, channels, and cron triggers."""

from __future__ import annotations

import argparse
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from astrabox.cli.client import ApiClient, as_items, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.inputs import (
    build_params,
    ensure_mapping_list,
    parse_json_object,
    parse_kv_pairs,
    read_bytes_source,
    read_json_object_source,
    read_json_value_source,
    read_secret_source,
    read_text_source,
    require_confirmation,
)
from astrabox.cli.output import EXIT_FAILED, EXIT_OK, EXIT_USAGE, FORMAT_JSON, CliError, emit
from astrabox.common.utils.webhook_signature import webhook_signature

_DEPLOYMENT_COLUMNS = (
    "name",
    "scene",
    "enabled",
    "auth_summary",
    "trigger_url",
    "deployment_id",
)
_PROVIDER_COLUMNS = (
    "channel",
    "scene",
    "uses_trigger_secret",
    "can_configure_execution_user",
    "callback_path",
)
_RUN_COLUMNS = ("run_id", "status", "trigger", "session_id", "scheduled_for", "created_at", "error")
_DELIVERY_COLUMNS = (
    "item_id",
    "state",
    "channel_name",
    "attempts",
    "participant",
    "recall_timestamp",
    "session_id",
    "last_error",
    "created_at",
)
_ACCOUNT_LINK_COLUMNS = ("participant", "user_id", "linked_by", "linked_at")
_SCHEDULE_COLUMNS = (
    "name",
    "enabled",
    "agent_id",
    "source_assistant_id",
    "deployment_id",
    "updated_at",
)


def register(subparsers: Any) -> None:
    """Register ``astrabox deployment`` and ``astrabox schedule`` groups."""
    common = connection_flags()
    _register_deployment_group(subparsers, common)
    _register_schedule_group(subparsers, common)


def _add_scope_flags(parser: argparse.ArgumentParser, *, required: bool) -> None:
    scope = parser.add_mutually_exclusive_group(required=required)
    scope.add_argument("--agent", help="Agent ID owning the Deployment.")
    scope.add_argument("--assistant", help="Assistant ID owning the Deployment.")


def _add_prompt_flags(parser: argparse.ArgumentParser) -> None:
    template = parser.add_mutually_exclusive_group()
    template.add_argument(
        "--channel-prompt-template", metavar="TEXT",
        help="Complete agent_decided group prompt. Include {{message}} once. An empty string restores the default.",
    )
    template.add_argument(
        "--channel-prompt-template-file", metavar="PATH",
        help="Read a UTF-8 group template from a file or - for stdin.",
    )
    template.add_argument(
        "--reset-channel-prompt", action="store_true",
        help="Clear a custom group template and use the platform default.",
    )


def _apply_prompt_flags(args: argparse.Namespace, payload: dict[str, Any]) -> None:
    if args.channel_prompt_template_file is not None:
        payload["channel_prompt_template"] = read_text_source(
            args.channel_prompt_template_file, label="channel prompt template",
        )
    elif args.reset_channel_prompt or args.channel_prompt_template is not None:
        payload["channel_prompt_template"] = args.channel_prompt_template or None


def _add_mutation_flags(parser: argparse.ArgumentParser, *, is_create: bool) -> None:
    if is_create:
        parser.add_argument(
            "--scene",
            help="Trigger scene: hmac, scheduler, schedule, or channel:<provider>.",
        )
    else:
        parser.add_argument(
            "--scene",
            help="Trigger scene (changing to/from schedule or channel scenes is refused).",
        )
    parser.add_argument("--name", help="Optional human-readable Deployment name.")
    enabled_group = parser.add_mutually_exclusive_group()
    enabled_group.add_argument(
        "--enabled",
        dest="enabled",
        action="store_true",
        default=None,
        help="Enable this Deployment.",
    )
    enabled_group.add_argument(
        "--disabled",
        dest="enabled",
        action="store_false",
        help="Disable this Deployment.",
    )
    parser.add_argument("--prompt-prefix", help="Prefix prepended to triggered Session inputs.")
    parser.add_argument("--response-instruction", help="Guidance for the response judge.")
    _add_prompt_flags(parser)
    parser.add_argument("--schedule-cron", help="Five-field cron expression for scene=schedule.")
    parser.add_argument("--schedule-timezone", help="IANA timezone for scene=schedule.")
    parser.add_argument(
        "--execution-mode",
        choices=("owner", "account", "linked"),
        help="Who channel messages execute as.",
    )
    parser.add_argument("--execution-user-id", help="Execution user ID for execution-mode=account.")
    parser.add_argument(
        "--attention-policy",
        choices=("all", "mentions", "participated", "proactive", "agent_decided"),
        help=(
            "Channel attention policy. In agent_decided groups, ordinary group messages, "
            "@mentions, console prompts and background continuations require reply_to_channel "
            "to publish text."
        ),
    )
    parser.add_argument(
        "--allowed-participant",
        action="append",
        dest="allowed_participants",
        default=None,
        metavar="PARTICIPANT",
        help="Allowed external sender identity (repeatable).",
    )
    parser.add_argument(
        "--clear-allowed-participants",
        action="store_true",
        help="Set allowed_participants to [].",
    )
    signed_group = parser.add_mutually_exclusive_group()
    signed_group.add_argument(
        "--signed-requests",
        dest="signed_requests",
        action="store_true",
        default=None,
        help="Set channel_config.signed_requests=true.",
    )
    signed_group.add_argument(
        "--no-signed-requests",
        dest="signed_requests",
        action="store_false",
        help="Set channel_config.signed_requests=false.",
    )
    parser.add_argument("--channel-config-json", help="Channel configuration as a JSON object.")
    parser.add_argument(
        "--channel-config-file",
        metavar="PATH",
        help="Read channel_config JSON object from file or - for stdin.",
    )
    parser.add_argument(
        "--secret-file",
        metavar="PATH",
        help="Read trigger secret from file or - for stdin.",
    )
    parser.add_argument(
        "--credentials-file",
        metavar="PATH",
        help="Read channel credentials JSON object from file or - for stdin.",
    )
    parser.add_argument(
        "--from-file",
        metavar="PATH",
        help="Read full request JSON object from file or - for stdin.",
    )


def _register_deployment_group(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser(
        "deployment",
        help="Manage webhooks, schedules, channel bindings, and deliveries.",
        description=(
            "Create, inspect, trigger, and debug Deployments (webhooks, schedules, "
            "and channel bindings) on Agents or Assistants."
        ),
    )
    commands = group.add_subparsers(dest="deployment_command", required=True)

    providers = commands.add_parser(
        "providers",
        parents=[common],
        help="List installed channel providers and their configuration contracts.",
    )
    providers.add_argument("--agent", help="Evaluate execution-user permissions for this Agent ID.")
    providers.add_argument("--admin", action="store_true", help="Query the admin catalog endpoint.")
    providers.set_defaults(func=_cmd_providers)

    listing = commands.add_parser(
        "list",
        parents=[common],
        help="List Deployments (all manageable, or scoped to an Agent/Assistant).",
    )
    _add_scope_flags(listing, required=False)
    listing.set_defaults(func=_cmd_list)

    get_cmd = commands.add_parser(
        "get",
        parents=[common],
        help="Inspect one Deployment, its trigger URL, callback URL, and auth contract.",
    )
    get_cmd.add_argument("deployment_id", help="Deployment ID.")
    _add_scope_flags(get_cmd, required=False)
    get_cmd.set_defaults(func=_cmd_get)

    preview = commands.add_parser(
        "preview-prompt", parents=[common],
        help="Validate and render a group prompt without changing a binding or posting a message.",
        description="Render locally using the CLI's template engine. Only a deployment ID reads the server.",
    )
    preview.add_argument("deployment_id", nargs="?", help="Read this binding as the starting configuration.")
    _add_scope_flags(preview, required=False)
    _add_prompt_flags(preview)
    preview.add_argument("--from-file", metavar="PATH", help="Overlay a Deployment JSON file or - for stdin.")
    preview.add_argument("--message", default="这周的报表怎么还没有更新？", help="Sample group message.")
    preview.add_argument("--participant", default="Alex", help="Sample sender.")
    preview.add_argument("--timestamp", default="2026-12-16T09:15:00Z", help="Sample message timestamp.")
    preview.add_argument("--mentioned", action="store_true", help="Simulate a group @mention.")
    history = preview.add_mutually_exclusive_group()
    history.add_argument("--with-history", action="store_true", help="Include a sample prior message.")
    history.add_argument("--history-file", metavar="PATH", help="JSON array of {timestamp, participant, content} or -.")
    preview.add_argument("--validate-only", action="store_true", help="Check the configuration without printing it.")
    preview.set_defaults(func=_cmd_preview_prompt)

    create = commands.add_parser(
        "create",
        parents=[common],
        help="Create a webhook, schedule, or channel Deployment.",
    )
    _add_scope_flags(create, required=True)
    _add_mutation_flags(create, is_create=True)
    create.set_defaults(func=_cmd_create)

    update = commands.add_parser(
        "update",
        parents=[common],
        help="Update an existing Deployment.",
    )
    update.add_argument("deployment_id", help="Deployment ID.")
    _add_scope_flags(update, required=True)
    _add_mutation_flags(update, is_create=False)
    update.set_defaults(func=_cmd_update)

    enable = commands.add_parser("enable", parents=[common], help="Enable a Deployment.")
    enable.add_argument("deployment_id", help="Deployment ID.")
    _add_scope_flags(enable, required=True)
    enable.set_defaults(func=_cmd_toggle, target_enabled=True)

    disable = commands.add_parser("disable", parents=[common], help="Disable a Deployment.")
    disable.add_argument("deployment_id", help="Deployment ID.")
    _add_scope_flags(disable, required=True)
    disable.set_defaults(func=_cmd_toggle, target_enabled=False)

    delete = commands.add_parser("delete", parents=[common], help="Delete a Deployment.")
    delete.add_argument("deployment_id", help="Deployment ID.")
    _add_scope_flags(delete, required=True)
    delete.add_argument("--yes", action="store_true", help="Confirm permanent deletion.")
    delete.set_defaults(func=_cmd_delete)

    runs = commands.add_parser("runs", parents=[common], help="List recent Runs of a Deployment.")
    runs.add_argument("deployment_id", help="Deployment ID.")
    _add_scope_flags(runs, required=True)
    runs.add_argument("--limit", type=int, default=50, help="Maximum Runs to return.")
    runs.set_defaults(func=_cmd_runs)

    trigger = commands.add_parser(
        "trigger",
        parents=[common],
        help="Trigger an immediate Run via the authenticated management API.",
    )
    trigger.add_argument("deployment_id", help="Deployment ID.")
    _add_scope_flags(trigger, required=True)
    trigger.set_defaults(func=_cmd_trigger_run)

    replay = commands.add_parser("replay", parents=[common], help="Replay a previous Deployment Run.")
    replay.add_argument("deployment_id", help="Deployment ID.")
    replay.add_argument("run_id", help="Run ID to replay.")
    _add_scope_flags(replay, required=True)
    replay.set_defaults(func=_cmd_replay_run)

    deliveries = commands.add_parser(
        "deliveries",
        parents=[common],
        help="Inspect recent inbound channel deliveries and failure summaries.",
    )
    deliveries.add_argument("deployment_id", help="Deployment ID.")
    _add_scope_flags(deliveries, required=True)
    deliveries.add_argument("--limit", type=int, default=50, help="Maximum deliveries to return.")
    deliveries.set_defaults(func=_cmd_deliveries)

    fire = commands.add_parser(
        "fire-webhook",
        parents=[common],
        help="Send a signed or unsigned POST to /api/v1/deployments/{id}/trigger.",
    )
    fire.add_argument("deployment_id", help="Deployment ID.")
    fire.add_argument(
        "--payload-file",
        metavar="PATH",
        help="Payload bytes file or - for stdin (default: {}).",
    )
    fire.add_argument(
        "--secret-file",
        metavar="PATH",
        help="HMAC secret file or - for stdin; signs X-Webhook-Timestamp/Signature.",
    )
    fire.add_argument(
        "--bearer-secret-file",
        metavar="PATH",
        help="Scheduler secret file or - for stdin; sends X-Webhook-Secret.",
    )
    fire.add_argument("--content-type", default="application/json", help="Request Content-Type.")
    fire.add_argument(
        "-H",
        "--header",
        action="append",
        dest="headers",
        default=[],
        metavar="KEY=VALUE",
        help="Additional HTTP header (repeatable).",
    )
    fire.set_defaults(func=_cmd_fire_webhook)

    exposed = commands.add_parser(
        "exposed-port-url",
        parents=[common],
        help="Resolve the public URL of a Deployment's exposed port.",
    )
    exposed.add_argument("deployment_id", help="Deployment ID.")
    exposed.add_argument("port", type=int, help="Exposed TCP port number.")
    exposed.set_defaults(func=_cmd_exposed_port_url)

    links = commands.add_parser(
        "account-link",
        help="Manage participant-to-user execution links on an Agent channel binding.",
    )
    link_cmds = links.add_subparsers(dest="account_link_command", required=True)

    link_list = link_cmds.add_parser("list", parents=[common], help="List linked participants.")
    link_list.add_argument("deployment_id", help="Deployment ID.")
    link_list.add_argument("--agent", required=True, help="Owning Agent ID.")
    link_list.set_defaults(func=_cmd_link_list)

    link_set = link_cmds.add_parser("set", parents=[common], help="Link a participant to a user.")
    link_set.add_argument("deployment_id", help="Deployment ID.")
    link_set.add_argument("--agent", required=True, help="Owning Agent ID.")
    link_set.add_argument("--participant", required=True, help="External participant id.")
    link_set.add_argument("--user-id", required=True, help="AstraBox user ID.")
    link_set.set_defaults(func=_cmd_link_set)

    link_del = link_cmds.add_parser("delete", parents=[common], help="Remove a participant link.")
    link_del.add_argument("deployment_id", help="Deployment ID.")
    link_del.add_argument("--agent", required=True, help="Owning Agent ID.")
    link_del.add_argument("--participant", required=True, help="External participant id.")
    link_del.add_argument("--yes", action="store_true", help="Confirm deletion.")
    link_del.set_defaults(func=_cmd_link_delete)


def _register_schedule_group(subparsers: Any, common: argparse.ArgumentParser) -> None:
    group = subparsers.add_parser(
        "schedule",
        help="Manage your personal scheduled tasks (/api/v1/me/schedules).",
    )
    commands = group.add_subparsers(dest="schedule_command", required=True)

    listing = commands.add_parser("list", parents=[common], help="List personal schedules.")
    listing.add_argument("--source-assistant", help="Filter by originating Assistant ID.")
    listing.set_defaults(func=_cmd_schedule_list)

    create = commands.add_parser("create", parents=[common], help="Create a personal schedule.")
    create.add_argument("--name", required=True, help="Schedule name.")
    create.add_argument("--schedule-cron", required=True, help="Five-field cron expression.")
    create.add_argument("--schedule-timezone", required=True, help="IANA timezone.")
    create.add_argument("--prompt-prefix", required=True, help="Prompt sent on each scheduled Run.")
    create.add_argument("--source-assistant", required=True, help="Originating Assistant ID.")
    create.add_argument("--agent", help="Target Agent ID (omit to run on the Assistant itself).")
    create.set_defaults(func=_cmd_schedule_create)

    update = commands.add_parser("update", parents=[common], help="Update a personal schedule.")
    update.add_argument("deployment_id", help="Schedule deployment ID.")
    update.add_argument("--name", help="Updated schedule name.")
    update.add_argument("--schedule-cron", help="Updated five-field cron expression.")
    update.add_argument("--schedule-timezone", help="Updated IANA timezone.")
    update.add_argument("--prompt-prefix", help="Updated prompt.")
    ena = update.add_mutually_exclusive_group()
    ena.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    ena.add_argument("--disabled", dest="enabled", action="store_false")
    update.set_defaults(func=_cmd_schedule_update)

    enable = commands.add_parser("enable", parents=[common], help="Enable a personal schedule.")
    enable.add_argument("deployment_id", help="Schedule deployment ID.")
    enable.set_defaults(func=_cmd_schedule_toggle, target_enabled=True)

    disable = commands.add_parser("disable", parents=[common], help="Disable a personal schedule.")
    disable.add_argument("deployment_id", help="Schedule deployment ID.")
    disable.set_defaults(func=_cmd_schedule_toggle, target_enabled=False)

    delete = commands.add_parser("delete", parents=[common], help="Delete a personal schedule.")
    delete.add_argument("deployment_id", help="Schedule deployment ID.")
    delete.add_argument("--yes", action="store_true", help="Confirm deletion.")
    delete.set_defaults(func=_cmd_schedule_delete)

    runs = commands.add_parser("runs", parents=[common], help="List personal schedule Runs.")
    runs.add_argument("deployment_id", help="Schedule deployment ID.")
    runs.add_argument("--limit", type=int, default=50, help="Maximum Runs to return.")
    runs.set_defaults(func=_cmd_schedule_runs)

    trigger = commands.add_parser("trigger", parents=[common], help="Trigger a personal schedule.")
    trigger.add_argument("deployment_id", help="Schedule deployment ID.")
    trigger.set_defaults(func=_cmd_schedule_trigger)

    replay = commands.add_parser("replay", parents=[common], help="Replay a personal schedule Run.")
    replay.add_argument("deployment_id", help="Schedule deployment ID.")
    replay.add_argument("run_id", help="Run ID.")
    replay.set_defaults(func=_cmd_schedule_replay)


def _client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token))


def _scope_prefix(args: argparse.Namespace) -> str:
    if getattr(args, "agent", None):
        return f"/api/v1/admin/agents/{quote(str(args.agent), safe='')}/deployments"
    if getattr(args, "assistant", None):
        return f"/api/v1/assistants/{quote(str(args.assistant), safe='')}/deployments"
    raise CliError("either --agent or --assistant is required", exit_code=EXIT_USAGE)


def _auth_summary(item: Mapping[str, Any]) -> str:
    scene = str(item.get("scene") or "")
    if scene == "hmac":
        return "HMAC-SHA256 (X-Webhook-Timestamp + X-Webhook-Signature)"
    if scene == "scheduler":
        return "Secret (X-Webhook-Secret or Authorization: Bearer)"
    if scene == "schedule":
        return "Built-in scheduler"
    if scene.startswith("channel:"):
        channel_cfg = item.get("channel_config")
        if isinstance(channel_cfg, Mapping) and "signed_requests" in channel_cfg:
            signed = "true" if channel_cfg.get("signed_requests") else "false"
            return f"{scene} (signed_requests={signed})"
        return scene
    return scene


def _enrich_deployment(item: Mapping[str, Any], *, base_url: str) -> dict[str, Any]:
    dep = dict(item)
    deployment_id = str(dep.get("deployment_id") or "")
    scene = str(dep.get("scene") or "")
    dep["auth_summary"] = _auth_summary(dep)
    if deployment_id and scene != "schedule":
        dep["trigger_url"] = f"{base_url.rstrip('/')}/api/v1/deployments/{deployment_id}/trigger"
    else:
        dep["trigger_url"] = ""
    cb_base = str(dep.get("callback_base_url") or "")
    if cb_base:
        dep["callback_url"] = cb_base
    elif deployment_id and scene.startswith("channel:"):
        dep["callback_url"] = f"{base_url.rstrip('/')}/api/v1/deployments/{deployment_id}/callback"
    else:
        dep["callback_url"] = ""
    return dep


def _build_deployment_payload(
    args: argparse.Namespace,
    *,
    is_create: bool,
    existing_channel_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if getattr(args, "from_file", None):
        payload.update(read_json_object_source(args.from_file, label="deployment JSON"))

    if args.scene is not None:
        payload["scene"] = args.scene
    if is_create and not str(payload.get("scene") or "").strip():
        raise CliError("--scene (or scene in --from-file) is required", exit_code=EXIT_USAGE)
    if args.name is not None:
        payload["name"] = args.name
    if args.enabled is not None:
        payload["enabled"] = args.enabled
    if args.prompt_prefix is not None:
        payload["prompt_prefix"] = args.prompt_prefix
    if args.response_instruction is not None:
        payload["response_instruction"] = args.response_instruction
    _apply_prompt_flags(args, payload)
    if args.execution_mode is not None:
        payload["execution_mode"] = args.execution_mode
    if args.execution_user_id is not None:
        payload["execution_user_id"] = args.execution_user_id
    if args.attention_policy is not None:
        payload["attention_policy"] = args.attention_policy
    check_channel_prompt(payload)
    if args.clear_allowed_participants:
        payload["allowed_participants"] = []
    elif args.allowed_participants is not None:
        payload["allowed_participants"] = list(args.allowed_participants)

    if args.schedule_cron is not None or args.schedule_timezone is not None:
        sched = dict(payload.get("schedule") or {})
        if args.schedule_cron is not None:
            sched["cron"] = args.schedule_cron
        if args.schedule_timezone is not None:
            sched["timezone"] = args.schedule_timezone
        payload["schedule"] = sched

    channel_cfg: dict[str, Any] | None = None
    if isinstance(payload.get("channel_config"), Mapping):
        channel_cfg = dict(payload["channel_config"])
    if args.channel_config_file is not None and args.channel_config_json is not None:
        raise CliError(
            "pass either --channel-config-file or --channel-config-json, not both",
            exit_code=EXIT_USAGE,
        )
    if args.channel_config_file is not None:
        channel_cfg = read_json_object_source(args.channel_config_file, label="channel_config")
    elif args.channel_config_json is not None:
        channel_cfg = parse_json_object(args.channel_config_json, label="--channel-config-json")

    if args.signed_requests is not None:
        if channel_cfg is None:
            channel_cfg = dict(existing_channel_config or {})
        channel_cfg["signed_requests"] = bool(args.signed_requests)
    if channel_cfg is not None:
        payload["channel_config"] = channel_cfg

    if args.secret_file is not None:
        payload["secret"] = read_secret_source(args.secret_file, label="secret")
    if args.credentials_file is not None:
        payload["credentials"] = read_json_object_source(
            args.credentials_file, label="credentials"
        )
    return payload


def _cmd_providers(args: argparse.Namespace) -> int:
    with _client(args) as client:
        if args.admin:
            payload = client.get("/api/v1/admin/channel-providers")
        else:
            params = build_params({"agent_id": args.agent})
            payload = client.get("/api/v1/channel-providers", params=params or None)
    items = as_items(payload)
    emit(items, output=args.output, table=items, columns=_PROVIDER_COLUMNS)
    return EXIT_OK


def _cmd_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        path = (
            _scope_prefix(args)
            if (args.agent or args.assistant)
            else "/api/v1/admin/deployments"
        )
        items = [_enrich_deployment(item, base_url=client.base_url) for item in as_items(client.get(path))]
    emit(items, output=args.output, table=items, columns=_DEPLOYMENT_COLUMNS)
    return EXIT_OK


def _find_deployment_in_scope(
    client: ApiClient,
    deployment_id: str,
    *,
    agent: str | None = None,
    assistant: str | None = None,
) -> dict[str, Any]:
    if agent:
        path = f"/api/v1/admin/agents/{quote(agent, safe='')}/deployments"
    elif assistant:
        path = f"/api/v1/assistants/{quote(assistant, safe='')}/deployments"
    else:
        path = "/api/v1/admin/deployments"
    for item in as_items(client.get(path)):
        if str(item.get("deployment_id") or "") == deployment_id:
            return _enrich_deployment(item, base_url=client.base_url)
    raise CliError(f"deployment {deployment_id!r} not found", exit_code=EXIT_FAILED)


def _cmd_get(args: argparse.Namespace) -> int:
    with _client(args) as client:
        dep = _find_deployment_in_scope(
            client, args.deployment_id, agent=args.agent, assistant=args.assistant
        )
    emit(dep, output=args.output, table=[dep], columns=_DEPLOYMENT_COLUMNS)
    return EXIT_OK


def check_channel_prompt(config: Mapping[str, Any]) -> None:
    """Catch invalid group templates in preview, mutations and declarative dry runs."""
    if config.get("attention_policy") != "agent_decided" and config.get("channel_prompt_template") is None:
        return
    from astrabox.common.utils.errors import APIError
    from astrabox.core.service.orchestrator.channel_context import (
        require_single_channel_prompt,
        validate_channel_prompt_template,
    )

    if config.get("attention_policy", "agent_decided") != "agent_decided" or (
        "scene" in config and not str(config["scene"]).startswith("channel:")
    ):
        raise CliError("group templates require a channel with attention_policy agent_decided", exit_code=EXIT_USAGE)
    template = config.get("channel_prompt_template")
    try:
        require_single_channel_prompt(config.get("prompt_prefix"), config.get("response_instruction"))
        if template is not None:
            if not isinstance(template, str):
                raise ValueError("channel_prompt_template must be a string or null")
            validate_channel_prompt_template(template)
    except (APIError, ValueError) as exc:
        raise CliError(f"Invalid group prompt: {exc}", exit_code=EXIT_USAGE) from exc


def _cmd_preview_prompt(args: argparse.Namespace) -> int:
    from astrabox.core.service.orchestrator.channel_context import (
        CHANNEL_PROMPT_VARIABLES,
        DEFAULT_CHANNEL_PROMPT_TEMPLATE,
        channel_agent_decided_content,
    )

    config: dict[str, Any] = {}
    if args.deployment_id:
        with _client(args) as client:
            config = _find_deployment_in_scope(
                client, args.deployment_id, agent=args.agent, assistant=args.assistant,
            )
    if args.from_file:
        config.update(read_json_object_source(args.from_file, label="deployment JSON"))
    _apply_prompt_flags(args, config)
    template = config.get("channel_prompt_template")
    if template is None:
        template = DEFAULT_CHANNEL_PROMPT_TEMPLATE
    check_channel_prompt({**config, "channel_prompt_template": template})
    context = []
    if args.with_history:
        context = [{"timestamp": "2026-12-16T09:10:00Z", "participant": "Sam", "content": "昨天的报表是按时更新的。"}]
    elif args.history_file:
        rows = read_json_value_source(args.history_file, label="history")
        keys = ("timestamp", "participant", "content")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in keys) for row in rows
        ):
            raise CliError("history must be an array of {timestamp, participant, content} strings", exit_code=EXIT_USAGE)
        context = [{key: row[key] for key in keys} for row in rows]
    content = channel_agent_decided_content(
        args.message, context=context, participant=args.participant,
        timestamp=args.timestamp, mentioned=args.mentioned, template=template,
    )
    if args.output == FORMAT_JSON:
        result: dict[str, Any] = {"valid": True}
        if not args.validate_only:
            result.update(channel_prompt_template=template, variables=list(CHANNEL_PROMPT_VARIABLES), content=content)
        emit(result, output=args.output)
    else:
        print("OK" if args.validate_only else content)
    return EXIT_OK


def _cmd_create(args: argparse.Namespace) -> int:
    payload = _build_deployment_payload(args, is_create=True)
    desired_enabled = payload.pop("enabled", None)
    prefix = _scope_prefix(args)
    with _client(args) as client:
        created = client.post(prefix, json=payload)
        if (
            desired_enabled is False
            and isinstance(created, Mapping)
            and created.get("deployment_id")
        ):
            created = client.put(
                f"{prefix}/{quote(str(created['deployment_id']), safe='')}",
                json={"enabled": False},
            )
        enriched = (
            _enrich_deployment(created, base_url=client.base_url)
            if isinstance(created, Mapping)
            else created
        )
    rows = [enriched] if isinstance(enriched, Mapping) else []
    emit(enriched, output=args.output, table=rows, columns=_DEPLOYMENT_COLUMNS)
    return EXIT_OK


def _cmd_update(args: argparse.Namespace) -> int:
    prefix = _scope_prefix(args)
    with _client(args) as client:
        existing_cfg: Mapping[str, Any] | None = None
        if (
            args.signed_requests is not None
            and args.channel_config_file is None
            and args.channel_config_json is None
        ):
            current = _find_deployment_in_scope(
                client, args.deployment_id, agent=args.agent, assistant=args.assistant
            )
            cfg = current.get("channel_config")
            existing_cfg = cfg if isinstance(cfg, Mapping) else None
        payload = _build_deployment_payload(
            args, is_create=False, existing_channel_config=existing_cfg
        )
        if not payload:
            raise CliError("no update fields specified", exit_code=EXIT_USAGE)
        updated = client.put(
            f"{prefix}/{quote(args.deployment_id, safe='')}",
            json=payload,
        )
        enriched = (
            _enrich_deployment(updated, base_url=client.base_url)
            if isinstance(updated, Mapping)
            else updated
        )
    rows = [enriched] if isinstance(enriched, Mapping) else []
    emit(enriched, output=args.output, table=rows, columns=_DEPLOYMENT_COLUMNS)
    return EXIT_OK


def _cmd_toggle(args: argparse.Namespace) -> int:
    prefix = _scope_prefix(args)
    with _client(args) as client:
        updated = client.put(
            f"{prefix}/{quote(args.deployment_id, safe='')}",
            json={"enabled": bool(args.target_enabled)},
        )
        enriched = (
            _enrich_deployment(updated, base_url=client.base_url)
            if isinstance(updated, Mapping)
            else updated
        )
    rows = [enriched] if isinstance(enriched, Mapping) else []
    emit(enriched, output=args.output, table=rows, columns=_DEPLOYMENT_COLUMNS)
    return EXIT_OK


def _cmd_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete deployment {args.deployment_id!r}")
    prefix = _scope_prefix(args)
    with _client(args) as client:
        deleted = client.delete(f"{prefix}/{quote(args.deployment_id, safe='')}")
    emit(deleted, output=args.output, table=[deleted], columns=("deployment_id", "deleted"))
    return EXIT_OK


def _cmd_runs(args: argparse.Namespace) -> int:
    prefix = _scope_prefix(args)
    with _client(args) as client:
        payload = client.get(
            f"{prefix}/{quote(args.deployment_id, safe='')}/runs",
            params={"limit": args.limit},
        )
    items = as_items(payload)
    emit(items, output=args.output, table=items, columns=_RUN_COLUMNS)
    return EXIT_OK


def _cmd_trigger_run(args: argparse.Namespace) -> int:
    prefix = _scope_prefix(args)
    with _client(args) as client:
        run = client.post(f"{prefix}/{quote(args.deployment_id, safe='')}/runs")
    rows = [run] if isinstance(run, Mapping) else []
    emit(run, output=args.output, table=rows, columns=_RUN_COLUMNS)
    return EXIT_OK


def _cmd_replay_run(args: argparse.Namespace) -> int:
    prefix = _scope_prefix(args)
    with _client(args) as client:
        run = client.post(
            f"{prefix}/{quote(args.deployment_id, safe='')}/runs/{quote(args.run_id, safe='')}/replay"
        )
    rows = [run] if isinstance(run, Mapping) else []
    emit(run, output=args.output, table=rows, columns=_RUN_COLUMNS)
    return EXIT_OK


def _cmd_deliveries(args: argparse.Namespace) -> int:
    prefix = _scope_prefix(args)
    with _client(args) as client:
        try:
            payload = client.get(
                f"{prefix}/{quote(args.deployment_id, safe='')}/deliveries",
                params={"limit": args.limit},
            )
        except CliError as error:
            if error.details.get("status") == 404 and not error.code:
                raise CliError(
                    "delivery log inspection is not available on this server version",
                    exit_code=EXIT_FAILED,
                    details=error.details,
                ) from error
            raise
    items = ensure_mapping_list(payload, key="items")
    emit(payload, output=args.output, table=items, columns=_DELIVERY_COLUMNS)
    return EXIT_OK


def _cmd_fire_webhook(args: argparse.Namespace) -> int:
    body = (
        read_bytes_source(args.payload_file, label="payload")
        if args.payload_file is not None
        else b"{}"
    )
    headers = {"content-type": args.content_type}
    headers.update(parse_kv_pairs(args.headers, flag="--header"))
    if args.secret_file is not None:
        secret = read_secret_source(args.secret_file, label="webhook secret")
        timestamp = str(int(time.time()))
        headers["X-Webhook-Timestamp"] = timestamp
        headers["X-Webhook-Signature"] = webhook_signature(secret, timestamp, body)
    if args.bearer_secret_file is not None:
        bearer = read_secret_source(args.bearer_secret_file, label="webhook bearer secret")
        headers["X-Webhook-Secret"] = bearer

    with _client(args) as client:
        path = f"/api/v1/deployments/{quote(args.deployment_id, safe='')}/trigger"
        response = client.request_raw("POST", path, content=body, headers=headers)
        ack = client._unwrap(response, method="POST", path=path)
    rows = [ack] if isinstance(ack, Mapping) else []
    emit(ack, output=args.output, table=rows, columns=("deployment_id", "session_id", "status"))
    return EXIT_OK


def _cmd_exposed_port_url(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/exposed-ports/{quote(args.deployment_id, safe='')}/{int(args.port)}/url"
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_link_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(
            f"/api/v1/admin/agents/{quote(args.agent, safe='')}/deployments/{quote(args.deployment_id, safe='')}/account-links"
        )
    items = as_items(payload)
    emit(items, output=args.output, table=items, columns=_ACCOUNT_LINK_COLUMNS)
    return EXIT_OK


def _cmd_link_set(args: argparse.Namespace) -> int:
    with _client(args) as client:
        linked = client.put(
            f"/api/v1/admin/agents/{quote(args.agent, safe='')}/deployments/{quote(args.deployment_id, safe='')}/account-links",
            json={"participant": args.participant, "user_id": args.user_id},
        )
    rows = [linked] if isinstance(linked, Mapping) else []
    emit(linked, output=args.output, table=rows, columns=_ACCOUNT_LINK_COLUMNS)
    return EXIT_OK


def _cmd_link_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"unlink participant {args.participant!r}")
    with _client(args) as client:
        deleted = client.delete(
            f"/api/v1/admin/agents/{quote(args.agent, safe='')}/deployments/{quote(args.deployment_id, safe='')}/account-links",
            params={"participant": args.participant},
        )
    rows = [deleted] if isinstance(deleted, Mapping) else []
    emit(deleted, output=args.output, table=rows, columns=("participant", "deleted"))
    return EXIT_OK


def _cmd_schedule_list(args: argparse.Namespace) -> int:
    params = build_params({"source_assistant_id": args.source_assistant})
    with _client(args) as client:
        items = as_items(client.get("/api/v1/me/schedules", params=params or None))
    emit(items, output=args.output, table=items, columns=_SCHEDULE_COLUMNS)
    return EXIT_OK


def _cmd_schedule_create(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {
        "name": args.name,
        "prompt_prefix": args.prompt_prefix,
        "source_assistant_id": args.source_assistant,
        "schedule": {"cron": args.schedule_cron, "timezone": args.schedule_timezone},
    }
    if args.agent is not None:
        body["agent_id"] = args.agent
    with _client(args) as client:
        created = client.post("/api/v1/me/schedules", json=body)
    rows = [created] if isinstance(created, Mapping) else []
    emit(created, output=args.output, table=rows, columns=_SCHEDULE_COLUMNS)
    return EXIT_OK


def _cmd_schedule_update(args: argparse.Namespace) -> int:
    patch: dict[str, Any] = {}
    if args.name is not None:
        patch["name"] = args.name
    if args.prompt_prefix is not None:
        patch["prompt_prefix"] = args.prompt_prefix
    if args.enabled is not None:
        patch["enabled"] = args.enabled
    if args.schedule_cron is not None or args.schedule_timezone is not None:
        sched: dict[str, Any] = {}
        if args.schedule_cron is not None:
            sched["cron"] = args.schedule_cron
        if args.schedule_timezone is not None:
            sched["timezone"] = args.schedule_timezone
        patch["schedule"] = sched
    if not patch:
        raise CliError("no schedule update fields specified", exit_code=EXIT_USAGE)
    with _client(args) as client:
        updated = client.put(f"/api/v1/me/schedules/{quote(args.deployment_id, safe='')}", json=patch)
    rows = [updated] if isinstance(updated, Mapping) else []
    emit(updated, output=args.output, table=rows, columns=_SCHEDULE_COLUMNS)
    return EXIT_OK


def _cmd_schedule_toggle(args: argparse.Namespace) -> int:
    with _client(args) as client:
        updated = client.put(
            f"/api/v1/me/schedules/{quote(args.deployment_id, safe='')}",
            json={"enabled": bool(args.target_enabled)},
        )
    rows = [updated] if isinstance(updated, Mapping) else []
    emit(updated, output=args.output, table=rows, columns=_SCHEDULE_COLUMNS)
    return EXIT_OK


def _cmd_schedule_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete personal schedule {args.deployment_id!r}")
    with _client(args) as client:
        deleted = client.delete(f"/api/v1/me/schedules/{quote(args.deployment_id, safe='')}")
    emit(deleted, output=args.output, table=[deleted], columns=("deployment_id", "deleted"))
    return EXIT_OK


def _cmd_schedule_runs(args: argparse.Namespace) -> int:
    with _client(args) as client:
        items = as_items(
            client.get(
                f"/api/v1/me/schedules/{quote(args.deployment_id, safe='')}/runs",
                params={"limit": args.limit},
            )
        )
    emit(items, output=args.output, table=items, columns=_RUN_COLUMNS)
    return EXIT_OK


def _cmd_schedule_trigger(args: argparse.Namespace) -> int:
    with _client(args) as client:
        run = client.post(f"/api/v1/me/schedules/{quote(args.deployment_id, safe='')}/runs")
    rows = [run] if isinstance(run, Mapping) else []
    emit(run, output=args.output, table=rows, columns=_RUN_COLUMNS)
    return EXIT_OK


def _cmd_schedule_replay(args: argparse.Namespace) -> int:
    with _client(args) as client:
        run = client.post(
            f"/api/v1/me/schedules/{quote(args.deployment_id, safe='')}/runs/{quote(args.run_id, safe='')}/replay"
        )
    rows = [run] if isinstance(run, Mapping) else []
    emit(run, output=args.output, table=rows, columns=_RUN_COLUMNS)
    return EXIT_OK


__all__ = ["register"]
