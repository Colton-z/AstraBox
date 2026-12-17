"""Native A2A operations on the Agent CLI, using the deployment's normal identity."""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from astrabox.cli.client import DEFAULT_TIMEOUT_SECONDS, ApiClient, resolve_endpoint
from astrabox.cli.inputs import (
    build_params, read_json_object_source, read_json_value_source, read_text_source, require_confirmation,
)
from astrabox.cli.output import EXIT_AUTH, EXIT_OK, EXIT_USAGE, CliError, emit

_SEND = {"start", "follow-up", "answer"}
_TERMINAL = {"TASK_STATE_" + state for state in ("COMPLETED", "FAILED", "CANCELED", "REJECTED")}
_PUSH = {
    "create": "CreateTaskPushNotificationConfig", "list": "ListTaskPushNotificationConfigs",
    "get": "GetTaskPushNotificationConfig", "delete": "DeleteTaskPushNotificationConfig",
}


def register_task_commands(commands: Any, common: argparse.ArgumentParser) -> None:
    tasks = commands.add_parser(
        "task", help="Delegate work to an Agent over A2A.",
        description="Start, inspect and continue remote tasks. Use -o json from a local Agent.",
    )
    actions = tasks.add_subparsers(dest="task_command", required=True)
    for action, help_text in (
        ("start", "Start a new conversation and submit its first task."),
        ("follow-up", "Submit a new task in an existing task's conversation."),
        ("get", "Read a task's status, result and pending interaction."),
        ("answer", "Answer an existing task's explicit interaction."),
        ("list", "Page tasks by most recent status change."),
        ("subscribe", "Watch one running task. Print one JSON object per event."),
        ("cancel", "Ask the runtime to interrupt this task."),
        ("card", "Fetch the authenticated extended Agent Card."),
        ("push", "Manage webhook notifications for a task."),
    ):
        if action == "push":
            sub = actions.add_parser("push", help=help_text).add_subparsers(dest="push_command", required=True)
            for name in _PUSH:
                cmd = sub.add_parser(name, parents=[common])
                _target(cmd, task=True)
                if name == "create":
                    cmd.add_argument("--from-file", required=True, help="TaskPushNotificationConfig JSON, or - for stdin.")
                if name in {"get", "delete"}:
                    cmd.add_argument("config_id")
                if name == "list":
                    _page(cmd)
                if name == "delete":
                    cmd.add_argument("--yes", action="store_true", help="Confirm deleting this configuration.")
            continue
        cmd = actions.add_parser(action, parents=[common], help=help_text)
        _target(cmd, task=action not in {"start", "card", "list"})
        if action in _SEND:
            cmd.add_argument("--message-id", required=True, help="Stable ID. Reuse only for an identical retry.")
            cmd.add_argument("--push-config", help="JSON configuration file for asynchronous notifications, or -.")
            cmd.add_argument("--output-mode", action="append", choices=["application/json", "text/plain"])
            mode = cmd.add_mutually_exclusive_group()
            mode.add_argument("--stream", action="store_true", help="Print each native stream event as one JSON line.")
            mode.add_argument("--wait", action="store_true", help="Wait for completion or a pending interaction.")
        if action in {"start", "follow-up"}:
            text = cmd.add_mutually_exclusive_group()
            text.add_argument("--message", help="Text to send.")
            text.add_argument("--message-file", help="UTF-8 text file, or - for stdin.")
            cmd.add_argument("--attach", action="append", default=[], metavar="PATH", help="Send a local file. Repeatable.")
            cmd.add_argument("--data-file", help="JSON data part from a file, or - for stdin.")
            cmd.add_argument("--url", action="append", default=[], help="HTTPS reference. Repeatable.")
            cmd.add_argument("--reference-task-id", action="append", help="A previous task visible to you. Repeatable.")
            cmd.add_argument("--metadata-file", help="Message metadata JSON object, or - for stdin.")
        if action == "answer":
            cmd.add_argument("--interaction-id", required=True, help="Pending interaction from task get.")
            cmd.add_argument("--answer-file", required=True, help="Authorized JSON answer object, or - for stdin.")
        if action in _SEND | {"get", "list"}:
            cmd.add_argument("--history-length", type=int, help="Maximum recent messages. Zero omits history.")
        if action == "list":
            _page(cmd)
            cmd.add_argument("--context-id")
            cmd.add_argument("--status", help="Task state, e.g. working or TASK_STATE_INPUT_REQUIRED.")
            cmd.add_argument("--updated-since", help="Inclusive UTC status timestamp in RFC 3339 format.")
            cmd.add_argument("--include-artifacts", action="store_true")
        if action == "cancel":
            cmd.add_argument("--yes", action="store_true", help="Confirm stopping work in the task's context.")


def _target(cmd: argparse.ArgumentParser, *, task: bool) -> None:
    cmd.add_argument("agent_id", help="Target Agent ID.")
    if task:
        cmd.add_argument("task_id", help="Task ID from this target Agent.")
    cmd.add_argument("--binding", choices=["jsonrpc", "http", "grpc"], default="jsonrpc", help="A2A binding.")
    cmd.add_argument("--grpc-target", metavar="HOST:PORT", help="Trusted gRPC TLS address from the Agent Card.")
    cmd.add_argument("--grpc-ca", metavar="FILE", help="PEM CA bundle for a private gRPC deployment.")
    cmd.add_argument("--outcome", action="store_true", help="Request the task-outcome extension.")
    cmd.add_argument("--timeout", type=float, help="HTTP read timeout or gRPC deadline in seconds.")
    cmd.set_defaults(func=_cmd_task)


def _page(cmd: argparse.ArgumentParser) -> None:
    cmd.add_argument("--page-size", type=int, choices=range(1, 101), metavar="1-100")
    cmd.add_argument("--page-token", help="The last page's nextPageToken.")


def _segment(value: str) -> str:
    if not value.strip() or value in {".", ".."} or "/" in value or "\\" in value:
        raise CliError("A valid identifier is required", exit_code=EXIT_USAGE)
    return quote(value, safe="")


def _http(method: str, params: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    if method in {"SendMessage", "SendStreamingMessage"}:
        return "POST", "/message:stream" if method == "SendStreamingMessage" else "/message:send", params
    if method == "GetExtendedAgentCard":
        return "GET", "/extendedAgentCard", {}
    if method == "ListTasks":
        return "GET", "/tasks", params
    body = params.copy()
    if method in _PUSH.values():
        path = f"/tasks/{_segment(body.pop('taskId'))}/pushNotificationConfigs"
        if method == _PUSH["create"]:
            return "POST", path, body
        if method == _PUSH["list"]:
            return "GET", path, body
        return "GET" if method == _PUSH["get"] else "DELETE", path + "/" + _segment(body.pop("id")), {}
    path = "/tasks/" + _segment(body.pop("id"))
    if method == "GetTask":
        return "GET", path, body
    return "POST", path + (":cancel" if method == "CancelTask" else ":subscribe"), body


def _unwrap(data: Any, rpc_id: str | None) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise CliError("Invalid A2A response")
    if rpc_id is None:
        return data
    if data.get("jsonrpc") != "2.0" or data.get("id") != rpc_id:
        raise CliError("Invalid A2A response")
    error = data.get("error")
    if isinstance(error, dict):
        raise CliError(str(error.get("message") or "A2A request failed"), details={"rpc_code": error.get("code")})
    if "result" not in data or not isinstance(data["result"], (dict, type(None))):
        raise CliError("Missing A2A result")
    return data["result"] or {}


def _print_event(result: dict[str, Any]) -> bool:
    state = (result.get("task") or result.get("statusUpdate") or {}).get("status", {}).get("state")
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
    return state in _TERMINAL or "message" in result


def _grpc_call(
    args: argparse.Namespace, method: str, params: dict[str, Any], headers: dict[str, str],
) -> dict[str, Any]:
    import grpc
    from a2a.server.routes.common import serialize_list_tasks_response
    from a2a.types import a2a_pb2, a2a_pb2_grpc
    from google.protobuf.json_format import MessageToDict, ParseDict, ParseError
    from google.protobuf.message_factory import GetMessageClass

    descriptor = a2a_pb2.DESCRIPTOR.services_by_name["A2AService"].methods_by_name[method]
    try:
        request = ParseDict({**params, "tenant": args.agent_id}, GetMessageClass(descriptor.input_type)())
        authority = Path(args.grpc_ca).read_bytes() if args.grpc_ca else None
    except (OSError, ValueError, ParseError) as exc:
        raise CliError("Invalid gRPC parameters or CA file", exit_code=EXIT_USAGE) from exc
    credentials = grpc.composite_channel_credentials(
        grpc.ssl_channel_credentials(root_certificates=authority), args.grpc_credentials,
    )
    metadata = tuple((key.lower(), value) for key, value in headers.items())
    timeout = args.timeout or (7200 if descriptor.server_streaming or getattr(args, "wait", False) else DEFAULT_TIMEOUT_SECONDS)
    try:
        with grpc.secure_channel(args.grpc_target, credentials) as channel:
            call = getattr(a2a_pb2_grpc.A2AServiceStub(channel), method)
            response = call(request, timeout=timeout, metadata=metadata)
            if descriptor.server_streaming:
                done = False
                for item in response:
                    done = _print_event(MessageToDict(item))
                if not done:
                    raise CliError("A2A stream ended before a terminal event. Use task get or subscribe to resume.")
                return {}
            if method == "ListTasks":
                return serialize_list_tasks_response(response, bool(params.get("includeArtifacts")))
            return MessageToDict(response)
    except grpc.RpcError as exc:
        auth = exc.code() in {grpc.StatusCode.PERMISSION_DENIED, grpc.StatusCode.UNAUTHENTICATED}
        raise CliError(f"gRPC {exc.code().name}: {exc.details()}", exit_code=EXIT_AUTH if auth else 1) from None


def _call(client: ApiClient, args: argparse.Namespace, method: str, params: dict[str, Any]) -> dict[str, Any]:
    path = f"/api/v1/agents/{_segment(args.agent_id)}/a2a"
    headers = {"A2A-Version": "1.0"}
    if args.outcome:
        from astrabox.core.service.orchestrator.agent.a2a_task_outcome import TASK_OUTCOME_EXTENSION

        headers["A2A-Extensions"] = TASK_OUTCOME_EXTENSION
    if args.binding == "grpc":
        return _grpc_call(args, method, params, headers)
    rpc_id = None
    if args.binding == "jsonrpc":
        rpc_id = str(uuid.uuid4())
        verb = "POST"
        body = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}
    else:
        verb, suffix, body = _http(method, params)
        path += suffix
        headers["Content-Type"] = "application/a2a+json"
    if method in {"SubscribeToTask", "SendStreamingMessage"}:
        done = False
        headers["Accept"] = "text/event-stream"
        for event, text in client.stream_sse(
            verb, path, headers=headers, json=body, read_timeout=args.timeout or 7200,
        ):
            try:
                result = _unwrap(json.loads(text), rpc_id)
            except ValueError as exc:
                raise CliError("Invalid A2A stream event") from exc
            if event == "error":
                raise CliError(str(result.get("message") or "A2A stream failed"))
            done = _print_event(result)
        if not done:
            raise CliError("A2A stream ended before a terminal event. Use task get or subscribe to resume.")
        return {}
    response = client.request_raw(
        verb, path, headers=headers, params=body if verb == "GET" else None,
        json=body if verb == "POST" else None,
    )
    try:
        data = response.json()
    except ValueError:
        data = None
    if not response.is_success:
        reason = data.get("message") if isinstance(data, dict) else ""
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            reason = data["error"].get("message")
        raise CliError(str(reason or f"A2A HTTP {response.status_code}"),
                       exit_code=EXIT_AUTH if response.status_code in (401, 403) else 1)
    if method == "DeleteTaskPushNotificationConfig" and rpc_id is None and not response.content:
        return {}
    return _unwrap(data, rpc_id)


def _task(result: dict[str, Any], expected: str | None = None) -> dict[str, Any]:
    task = result.get("task", result)
    if (
        not isinstance(task, dict) or not task.get("id") or not task.get("contextId")
        or not isinstance(task.get("metadata"), dict) or not task["metadata"].get("session_id")
        or not isinstance(task.get("status"), dict) or not task["status"].get("state")
    ):
        raise CliError("A2A response did not include a task, context, Session and state")
    if expected and task["id"] != expected:
        raise CliError("A2A response identified a different task")
    return task


def _parts(args: argparse.Namespace) -> list[dict[str, Any]]:
    from astrabox.config.settings import MAX_ATTACHMENT_BYTES, MAX_ATTACHMENTS

    text = read_text_source(args.message_file, label="message") if args.message_file else args.message
    parts: list[dict[str, Any]] = [{"text": text}] if text and text.strip() else []
    if args.data_file:
        parts.append({"data": read_json_value_source(args.data_file, label="data part"), "mediaType": "application/json"})
    parts.extend({"url": url} for url in args.url)
    if len(args.attach) > MAX_ATTACHMENTS:
        raise CliError(f"At most {MAX_ATTACHMENTS} attachments", exit_code=EXIT_USAGE)
    for name in args.attach:
        path = Path(name)
        try:
            if not path.is_file() or not 0 < path.stat().st_size <= MAX_ATTACHMENT_BYTES:
                raise CliError(f"Expected a non-empty file up to 25 MiB: {path}", exit_code=EXIT_USAGE)
            raw = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError as exc:
            raise CliError(f"Cannot read attachment {path}: {exc}", exit_code=EXIT_USAGE) from exc
        parts.append({
            "filename": path.name, "raw": raw, "mediaType": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        })
    if not parts:
        raise CliError("Provide a message, data, URL or attachment", exit_code=EXIT_USAGE)
    return parts


def _send(client: ApiClient, args: argparse.Namespace) -> dict[str, Any]:
    if not args.message_id.strip():
        raise CliError("--message-id must not be blank", exit_code=EXIT_USAGE)
    message: dict[str, Any] = {"role": "ROLE_USER", "messageId": args.message_id}
    if args.task_command == "answer":
        answer = read_json_object_source(args.answer_file, label="interaction answer")
        message["taskId"] = args.task_id
        message["parts"] = [{"data": {"interaction_id": args.interaction_id, "answer": answer}}]
    else:
        message["parts"] = _parts(args)
        if args.metadata_file:
            message["metadata"] = read_json_object_source(args.metadata_file, label="message metadata")
        if args.reference_task_id:
            message["referenceTaskIds"] = args.reference_task_id
        if args.task_command == "follow-up":
            previous = _task(_call(client, args, "GetTask", {"id": args.task_id}), args.task_id)
            message["contextId"] = previous["contextId"]
    config = build_params({
        "returnImmediately": not args.wait, "historyLength": args.history_length,
        "acceptedOutputModes": args.output_mode,
    })
    if args.push_config:
        config["taskPushNotificationConfig"] = read_json_object_source(args.push_config, label="push configuration")
    return _call(client, args, "SendStreamingMessage" if args.stream else "SendMessage", {
        "message": message, "configuration": config,
    })


def _push(client: ApiClient, args: argparse.Namespace) -> dict[str, Any]:
    command = args.push_command
    params = {"taskId": args.task_id}
    if command == "create":
        supplied = read_json_object_source(args.from_file, label="push configuration")
        if "taskId" in supplied and supplied["taskId"] != args.task_id:
            raise CliError("Push configuration refers to another task", exit_code=EXIT_USAGE)
        params.update(supplied)
    if command == "list":
        params.update(build_params({"pageSize": args.page_size, "pageToken": args.page_token}))
    if command in {"get", "delete"}:
        params["id"] = args.config_id
    if command == "delete":
        require_confirmation(args.yes, action="delete this notification configuration")
    result = _call(client, args, _PUSH[command], params)
    return {"deleted": True, **params} if command == "delete" else result


def _cmd_task(args: argparse.Namespace) -> int:
    action = args.task_command
    args.json_lines = action == "subscribe" or getattr(args, "stream", False)
    if args.timeout is not None and args.timeout <= 0:
        raise CliError("--timeout must be positive", exit_code=EXIT_USAGE)
    if getattr(args, "history_length", None) is not None and args.history_length < 0:
        raise CliError("--history-length cannot be negative", exit_code=EXIT_USAGE)
    if sum(getattr(args, field, None) == "-" for field in (
        "message_file", "metadata_file", "data_file", "answer_file", "push_config",
    )) > 1:
        raise CliError("Only one argument may read from stdin", exit_code=EXIT_USAGE)
    timeout = args.timeout or (7200 if getattr(args, "wait", False) else DEFAULT_TIMEOUT_SECONDS)
    endpoint = resolve_endpoint(endpoint=args.endpoint, token=args.token)
    if args.binding == "grpc":
        import grpc

        if not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\]):[0-9]{1,5}", args.grpc_target or ""):
            raise CliError("Specify a trusted --grpc-target HOST:PORT", exit_code=EXIT_USAGE)
        if not endpoint.token:
            raise CliError("gRPC requires a scoped API token", exit_code=EXIT_AUTH)
        args.grpc_credentials = grpc.access_token_call_credentials(endpoint.token)
    elif args.grpc_target or args.grpc_ca:
        raise CliError("gRPC flags require --binding grpc", exit_code=EXIT_USAGE)
    with ApiClient(endpoint, timeout=timeout) as client:
        if action == "push":
            emit(_push(client, args), output=args.output)
            return EXIT_OK
        if action == "card":
            emit(_call(client, args, "GetExtendedAgentCard", {}), output=args.output)
            return EXIT_OK
        if action == "list":
            status = "TASK_STATE_" + args.status.upper().replace("-", "_").removeprefix("TASK_STATE_") if args.status else None
            result = _call(client, args, "ListTasks", build_params({
                "pageSize": args.page_size, "pageToken": args.page_token, "status": status,
                "contextId": args.context_id, "statusTimestampAfter": args.updated_since,
                "historyLength": args.history_length, "includeArtifacts": args.include_artifacts,
            }))
            emit(result, output=args.output)
            return EXIT_OK
        if action == "subscribe":
            _call(client, args, "SubscribeToTask", {"id": args.task_id})
            return EXIT_OK
        if action == "get":
            task = _task(_call(client, args, "GetTask", build_params({
                "id": args.task_id, "historyLength": args.history_length,
            })), args.task_id)
        elif action == "cancel":
            require_confirmation(args.yes, action="interrupt this task")
            task = _task(_call(client, args, "CancelTask", {"id": args.task_id}), args.task_id)
        else:
            result = _send(client, args)
            if args.stream:
                return EXIT_OK
            task = _task(result, args.task_id if action == "answer" else None)
    payload = {"task": task, "context_id": task["contextId"], "session_id": task["metadata"]["session_id"]}
    row = {"task_id": task["id"], "state": task["status"]["state"], "session_id": payload["session_id"],
           "context_id": payload["context_id"]}
    emit(payload, output=args.output, table=None if action == "get" or getattr(args, "wait", False) else [row])
    return EXIT_OK
