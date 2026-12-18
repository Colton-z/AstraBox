"""Agent task and schedule tools over existing platform services.

The task tools are A2A's operations on the caller's Agent conversations. An
Assistant or Agent conversation calls them for its owner through the in-box
``agents`` server (:func:`call_agent_tool`), labelled as that conversation; a
person's own MCP client calls them as that person through the deployment's
``/api/v1/mcp`` endpoint (:func:`call_task_tool`).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from a2a.server.routes.common import serialize_list_tasks_response
from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import A2A_ERROR_MAPPING, A2AError, InternalError
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value
from starlette.exceptions import HTTPException

from astrabox.common.utils.errors import APIError
from astrabox.deploy.public_path import public_path
from astrabox.core.service.orchestrator.agent.agent_collaboration import (
    CONVERSATION_TOOLS, collaboration_access, collaboration_peers,
)
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.common.utils.user_context import (
    UserContext,
    reset_current_user_context,
    set_current_user_context,
)


def _string(description: str) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "description": description}


def agent_tools() -> list[dict[str, Any]]:
    agent = _string("The target AstraBox Agent ID, without an astrabox/ prefix.")
    message = _string("The text to deliver to the target Agent.")
    message_id = _string("Choose a unique stable ID for this message. Retry with the same ID and identical arguments.")
    deployment = _string("The personal schedule's deployment_id.")
    schedule = {"type": "object", "properties": {
        "cron": _string("Five-field cron expression."),
        "timezone": _string("IANA timezone, for example Asia/Shanghai."),
    }, "required": ["cron", "timezone"], "additionalProperties": False}
    history = {"type": "integer", "minimum": 0, "description": "Maximum recent task messages. Use zero to omit them."}
    extra_parts = {
        "reference_task_ids": {
            "type": "array", "items": _string("Earlier task ID"), "maxItems": 10,
            "description": "Earlier tasks within your collaboration scope to give the target as context.",
        },
        "data": {"type": "object", "description": "Optional JSON data to send with the message."},
    }
    definitions = [
        ("list_agent_peers", "Find the Agents you can work with, without opening any conversation history.", {
            "query": _string("Filter Agent names."),
        }, []),
        ("get_agent_card", "Read one authorized Agent's A2A capabilities and skills.", {
            "agent_id": agent,
        }, ["agent_id"]),
        ("list_agent_tasks", "List tasks for the target Agent by latest status change. Continue with nextPageToken.", {
            "agent_id": agent, "context_id": _string("Limit results to one A2A context."),
            "status": _string("A2A state, e.g. TASK_STATE_WORKING."),
            "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
            "page_token": _string("The previous page's nextPageToken."),
            "history_length": history, "include_artifacts": {"type": "boolean"},
            "updated_since": _string("Inclusive RFC 3339 status timestamp."),
        }, ["agent_id"]),
        ("cancel_agent_task", "Request cancellation of a task when the user asks; an Agent conversation may cancel only tasks it delegated. Check its state with get_agent_task.", {
            "agent_id": agent, "task_id": _string("The task's ID."),
        }, ["agent_id", "task_id"]),
        ("list_agent_conversations", "List the user's existing platform conversations by title. This inventory contains AstraBox Agent conversations, including those started in the console before any A2A exchange. Use it for broad questions such as which conversations the user has, as well as explicit Agent or A2A conversation questions. State that the returned scope is Agent conversations. Native session_search, a2a_list and a2a_history recall Hermes-local records, not this inventory. Search by Agent name or conversation title. Returns current names, stable Session IDs and A2A context IDs; use these IDs for messaging. Continue a page with next_cursor. Reading does not send a message or start a business conversation.", {
            "agent_id": agent, "agent_query": _string("Search the Agent's name or display name."),
            "query": _string("Search the conversation title."),
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            "cursor": _string("The preceding page's next_cursor."),
        }, []),
        ("start_agent_task", "Start an independent task in a new conversation with the target Agent. No prior conversation or listing is needed. Returns task.id, context_id and session_id. Check progress with get_agent_task. For a follow-up, use send_agent_message with the returned session_id and a new message_id.", {
            "agent_id": agent, "message": message, "message_id": message_id, **extra_parts,
        }, ["agent_id", "message", "message_id"]),
        ("send_agent_message", "Continue an existing conversation with a new message_id. Keeps its native context and never creates a replacement conversation. Returns the A2A Task. Check progress with get_agent_task.", {
            "agent_id": agent, "session_id": _string("The session_id from start_agent_task or list_agent_conversations."),
            "message": message, "message_id": message_id, **extra_parts,
        }, ["agent_id", "session_id", "message", "message_id"]),
        ("get_agent_task", "Read the current status, result and public interaction contract using task.id from the delegation. Inspect the declared options before answering. This does not approve anything.", {
            "agent_id": agent, "task_id": _string("The exact A2A Task ID from the peer response."),
            "history_length": history,
            "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 30,
                             "description": "Wait up to this long for completion or a needed response."},
        }, ["agent_id", "task_id"]),
        ("answer_agent_task", "Answer the specified A2A Task interaction after the user explicitly supplies the answer or authorization. Read get_agent_task first. Copy the contract's declared decision ID (for example Codex accept, not a generic approve); preserve its scope. Never infer approval from a new task or ordinary text. Returns the current Task; read get_agent_task for subsequent progress.", {
            "agent_id": agent, "task_id": _string("The exact A2A Task ID."),
            "interaction_id": _string("The exact pending interaction_id from get_agent_task."),
            "answer": {"type": "object", "description": "The answer required by the public interaction contract: decision with a declared option ID, or answers for a form. Do not rename supplier decisions."},
            "message_id": _string("A unique stable ID for this answer. Reuse it only when retrying the identical answer to the same Task."),
        }, ["agent_id", "task_id", "interaction_id", "answer", "message_id"]),
        ("list_schedules", "List the owner's schedules created from this Assistant: the ones it runs itself and the ones an Agent runs.", {}, []),
        ("create_schedule", "Create a schedule the owner asked for: a routine at a time or frequency they named, such as a briefing every weekday at 8. Without agent_id this Assistant runs it, and each run's reply arrives in its main conversation; with agent_id that Agent runs it in a conversation of its own. Each invocation has its own durable Run. Use the owner's chosen timezone. The owner sees and manages every schedule in Personal schedules. For watching something and speaking up only when it matters, use your own cronjob_manage instead.", {
            "agent_id": _string("The platform Agent id from its discovered A2A Agent Card; omit it for this Assistant to run the schedule itself."),
            "name": _string("A short user-facing name."),
            "prompt": _string("The complete instruction for each invocation."), "schedule": schedule,
        }, ["name", "prompt", "schedule"]),
        ("update_schedule", "Update, pause or resume a personal schedule.", {"deployment_id": deployment,
            "patch": {"type": "object", "properties": {"enabled": {"type": "boolean"},
                "name": _string("User-facing name."), "prompt_prefix": _string("Complete invocation instruction."),
                "schedule": schedule}, "additionalProperties": False}}, ["deployment_id", "patch"]),
        ("delete_schedule", "Delete a personal schedule after the owner asks to remove it.", {"deployment_id": deployment}, ["deployment_id"]),
        ("list_schedule_runs", "Read the original Run records for a personal schedule, including Session links and failures.", {
            "deployment_id": deployment, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, ["deployment_id"]),
        ("run_schedule", "Run a personal schedule once without moving its calendar.", {"deployment_id": deployment}, ["deployment_id"]),
        ("replay_schedule_run", "Replay one prior Run as a new invocation with its captured instruction.", {
            "deployment_id": deployment, "run_id": _string("The Run to replay.")}, ["deployment_id", "run_id"]),
    ]
    return [{"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": properties, "required": required, "additionalProperties": False,
    }} for name, description, properties, required in definitions]


def _validate(args: dict[str, Any], schema: dict[str, Any]) -> None:
    """Refuse malformed MCP values before service dispatch."""
    def check(value: Any, spec: dict[str, Any], path: str) -> None:
        kind = spec.get("type")
        valid = {
            "object": isinstance(value, dict), "string": isinstance(value, str), "array": isinstance(value, list),
            "integer": type(value) is int, "boolean": type(value) is bool,
        }.get(kind, True)
        if not valid:
            raise APIError(code="INVALID_REQUEST", message=f"{path} must be {kind}", status_code=400)
        if kind == "string" and spec.get("minLength") and not value.strip():
            raise APIError(code="INVALID_REQUEST", message=f"{path} must not be blank", status_code=400)
        if kind == "integer" and not spec.get("minimum", value) <= value <= spec.get("maximum", value):
            raise APIError(code="INVALID_REQUEST", message=f"{path} is out of range", status_code=400)
        if kind == "array":
            if len(value) > spec.get("maxItems", len(value)):
                raise APIError(code="INVALID_REQUEST", message=f"Too many values for {path}", status_code=400)
            for item in value:
                check(item, spec["items"], path)
        if kind == "object":
            properties = spec.get("properties", {})
            if set(spec.get("required", [])) - set(value) or (
                spec.get("additionalProperties") is False and set(value) - set(properties)
            ):
                raise APIError(code="INVALID_REQUEST", message=f"{path} has missing or unknown fields", status_code=400)
            for key, child in value.items():
                if key in properties:
                    check(child, properties[key], f"{path}.{key}")
    check(args, schema, "arguments")


def task_tools() -> list[dict[str, Any]]:
    """The A2A task tools, without an Assistant's schedule tools."""
    return [tool for tool in agent_tools() if tool["name"] in CONVERSATION_TOOLS]


async def call_task_tool(*, name: str, args: dict[str, Any], user: UserContext) -> dict[str, Any]:
    """Run one task tool for ``user`` themselves, from their own MCP client."""
    schema = next(tool["inputSchema"] for tool in task_tools() if tool["name"] == name)
    _validate(args, schema)
    if name == "list_agent_peers":
        return _peers(await collaboration_peers(user, source_agent=None), args)
    if name == "list_agent_conversations":
        return await _list_conversations(args, user, source_agent=None)
    return await _call_a2a_tool(name, args, user, sender=None)


def _peers(peers: list[dict[str, Any]], args: dict[str, Any]) -> dict[str, Any]:
    needle = str(args.get("query") or "").casefold()
    return {"agents": [
        {"agent_id": peer["agent_id"], "name": peer["name"], "description": peer.get("description") or ""}
        for peer in peers if needle in str(peer["name"]).casefold()
    ]}


def _sender(source_binding: dict[str, Any] | None) -> dict[str, Any]:
    """The conversation a delegated message comes from, as its recipient is told."""
    if not source_binding or not (source_binding.get("session_id") or source_binding.get("assistant_id")):
        raise APIError(code="MCP_BINDING_NOT_FOUND", message="Message sender binding is required", status_code=404)
    source_id = str(source_binding.get("session_id") or source_binding["assistant_id"])
    kind = "session" if source_binding.get("session_id") else "assistant"
    return {"kind": kind, "id": source_id, "title": source_binding.get("title"),
            "url_path": public_path(f'/{"sessions" if kind == "session" else "assistants"}/{source_id}')}


async def call_agent_tool(
    *, name: str, args: dict[str, Any], user: UserContext, assistant_id: str,
    deployments: Any, source_binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one tool for the owner of the conversation ``source_binding`` names."""
    schema = next(tool["inputSchema"] for tool in agent_tools() if tool["name"] == name)
    _validate(args, schema)
    source_agent = (source_binding or {}).get("source_agent")
    if name == "list_agent_peers":
        return _peers(await collaboration_peers(user, source_agent=source_agent), args)
    if name == "list_agent_conversations":
        return await _list_conversations(args, user, source_agent=source_agent)
    if name in CONVERSATION_TOOLS:
        reference_agents = None
        if source_agent is not None:
            mode, selected = collaboration_access(source_agent)
            if mode == "selected":
                reference_agents = selected
            if mode == "disabled" or (mode == "selected" and args["agent_id"] not in selected):
                raise APIError(code="NOT_FOUND", message="Agent is not available for collaboration", status_code=404)
        if name == "send_agent_message" and args["session_id"] == (source_binding or {}).get("session_id"):
            raise APIError(code="INVALID_REQUEST", message="Choose another conversation", status_code=400)
        sender = _sender(source_binding) if name in {"start_agent_task", "send_agent_message", "cancel_agent_task"} else None
        return await _call_a2a_tool(name, args, user, sender=sender, reference_agents=reference_agents)
    if name == "list_schedules":
        return {"schedules": await deployments.list_personal_schedules(user, source_assistant_id=assistant_id)}
    if name == "create_schedule":
        return await deployments.create_personal_schedule(
            user, agent_id=args.get("agent_id"), source_assistant_id=assistant_id,
            name=args["name"], prompt_prefix=args["prompt"], schedule=args["schedule"],
        )
    if name == "update_schedule":
        return await deployments.update_personal_schedule(user, args["deployment_id"], patch=args["patch"])
    if name == "delete_schedule":
        await deployments.delete_personal_schedule(user, args["deployment_id"])
        return {"deployment_id": args["deployment_id"], "deleted": True}
    if name == "list_schedule_runs":
        return {"runs": await deployments.list_personal_schedule_runs(user, args["deployment_id"], limit=args.get("limit", 50))}
    if name == "run_schedule":
        return await deployments.trigger_personal_schedule(user, args["deployment_id"])
    if name == "replay_schedule_run":
        return await deployments.replay_personal_schedule_run(user, args["deployment_id"], args["run_id"])
    raise APIError(code="INVALID_REQUEST", message="unknown schedule tool", status_code=400)


async def _list_conversations(
    args: dict[str, Any], user: UserContext, *, source_agent: dict[str, Any] | None,
) -> dict[str, Any]:
    from astrabox.core.service.orchestrator.service_registry import get_agent_a2a_service

    peers = await collaboration_peers(user, source_agent=source_agent)
    needle = str(args.get("agent_query") or "").casefold()
    peers = [peer for peer in peers if (not args.get("agent_id") or peer["agent_id"] == args["agent_id"])
             and (not needle or needle in str(peer.get("name") or "").casefold()
                  or needle in str((peer.get("display_meta") or {}).get("display_name") or "").casefold())]
    by_id = {str(peer["agent_id"]): peer for peer in peers}
    page = await SessionRepository().list_user_sessions_page(
        user.user_id, agent_ids=list(by_id), query=str(args.get("query") or ""),
        limit=args.get("limit", 20), cursor=args.get("cursor"),
    )
    service = get_agent_a2a_service()
    conversations = []
    for session in page["sessions"]:
        agent_id = str(session["agent_id"])
        context_id = await service.context_for_session(user, agent_id, session["session_id"])
        peer = by_id[agent_id]
        conversations.append({
            "agent_id": agent_id,
            "agent_name": str((peer.get("display_meta") or {}).get("display_name") or peer["name"]),
            "session_id": session["session_id"], "title": session.get("title"),
            "context_id": context_id, "peer_key": "astrabox/" + agent_id,
            "state": session["state"], "source_type": session.get("source_type"),
            "updated_at": session["updated_at"],
            "session_url_path": public_path('/sessions/' + session["session_id"]),
        })
    return {"conversations": conversations, "has_more": page["has_more"], "next_cursor": page["next_cursor"]}


async def _call_a2a_tool(
    name: str, args: dict[str, Any], user: UserContext, *, sender: dict[str, Any] | None,
    reference_agents: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Adapt explicit interaction tools to the same A2A service as native peers.

    ``sender`` is the conversation acting for ``user``; None is the user acting
    as themselves.
    """
    from astrabox.core.service.orchestrator.service_registry import get_agent_a2a_service

    service = get_agent_a2a_service()
    token = set_current_user_context(user)
    try:
        if name == "get_agent_card":
            path = public_path(f"/api/v1/agents/{quote(args['agent_id'], safe='')}/a2a")
            return {"card": MessageToDict(await service.card(user, args["agent_id"], path))}
        if name == "list_agent_tasks":
            params = a2a.ListTasksRequest(
                context_id=args.get("context_id", ""), page_token=args.get("page_token", ""),
                page_size=args.get("page_size", 20), history_length=args.get("history_length", 0),
                include_artifacts=args.get("include_artifacts", False),
            )
            try:
                if "status" in args:
                    params.status = a2a.TaskState.Value(args["status"])
                if "updated_since" in args:
                    params.status_timestamp_after.FromJsonString(args["updated_since"])
            except (ValueError, OverflowError):
                raise APIError(code="INVALID_REQUEST", message="Invalid A2A filter", status_code=400) from None
            page = await service.list(user, args["agent_id"], params)
            return serialize_list_tasks_response(page, params.include_artifacts)
        if name == "cancel_agent_task":
            task = await service.cancel(
                user, args["agent_id"], a2a.CancelTaskRequest(id=args["task_id"]),
                origin=(sender["kind"], sender["id"]) if sender is not None else None,
            )
            return {"task": MessageToDict(task)}
        if name in {"start_agent_task", "send_agent_message"}:
            # An absent context lets A2A derive one from its durable message reservation.
            # A follow-up must resolve the supplied Session before it can submit anything.
            context_id = ""
            if name == "send_agent_message":
                context_id = await service.context_for_session(user, args["agent_id"], args["session_id"])
            parts = [a2a.Part(text=args["message"])]
            if "data" in args:
                parts.append(a2a.Part(data=ParseDict(args["data"], Value()), media_type="application/json"))
            task = await service.send(user, args["agent_id"], a2a.SendMessageRequest(
                message=a2a.Message(
                    message_id=args["message_id"], context_id=context_id, role=a2a.ROLE_USER,
                    parts=parts, reference_task_ids=args.get("reference_task_ids", []),
                ), configuration=a2a.SendMessageConfiguration(return_immediately=True),
            ), origin=sender, reference_agents=reference_agents)
            if name == "start_agent_task":
                return {"task": MessageToDict(task), "context_id": task.context_id,
                        "session_id": task.metadata["session_id"]}
        elif name == "get_agent_task":
            request = a2a.GetTaskRequest(id=args["task_id"])
            if "history_length" in args:
                request.history_length = args["history_length"]
            task = await service.get(user, args["agent_id"], request, wait_seconds=args.get("wait_seconds", 0))
        elif name == "answer_agent_task":
            task = await service.send(user, args["agent_id"], a2a.SendMessageRequest(
                message=a2a.Message(
                    message_id=args["message_id"], task_id=args["task_id"], role=a2a.ROLE_USER,
                    parts=[a2a.Part(data=ParseDict({
                        "interaction_id": args["interaction_id"], "answer": args["answer"],
                    }, Value()), media_type="application/json")],
                ),
                configuration=a2a.SendMessageConfiguration(return_immediately=True),
            ))
        else:
            raise APIError(code="INVALID_REQUEST", message="Unknown A2A operation", status_code=400)
        return {"task": MessageToDict(task)}
    except A2AError as exc:
        mapping = A2A_ERROR_MAPPING.get(type(exc), A2A_ERROR_MAPPING[InternalError])
        code = str((exc.data or {}).get("code") or "")
        if not code:
            if mapping.http_code == 404:
                code = "NOT_FOUND"
            elif mapping.http_code >= 500:
                code = "UNEXPECTED_SERVER_ERROR"
            else:
                code = "INVALID_REQUEST"
        raise APIError(
            code=code, message=f"{mapping.reason}: {exc.message}",
            status_code=mapping.http_code, cause_code=mapping.reason,
        ) from None
    except HTTPException as exc:
        if exc.status_code == 401:
            raise APIError(code="UNAUTHORIZED", message=str(exc.detail), status_code=401) from None
        raise APIError(code="FORBIDDEN", message=str(exc.detail), status_code=exc.status_code) from None
    finally:
        reset_current_user_context(token)
