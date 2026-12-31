"""``astrabox session`` — complete Session, workspace file, terminal, share, and admin ops."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

from astrabox.cli.client import ApiClient, as_items, resolve_endpoint
from astrabox.cli.flags import connection_flags
from astrabox.cli.inputs import (
    add_attachment_flag,
    add_pagination_flags,
    build_params,
    input_files,
    input_message,
    parse_json_object,
    read_json_value_source,
    require_confirmation,
)
from astrabox.cli.output import EXIT_FAILED, EXIT_OK, EXIT_USAGE, FORMAT_JSON, CliError, emit

_SESSION_COLUMNS = ("session_id", "title", "agent_id", "state", "created_at")
_FILE_COLUMNS = ("name", "path", "kind", "size", "modified_at")


def register(subparsers: Any) -> None:
    """Register ``astrabox session`` on the top-level parser."""
    common = connection_flags()
    group = subparsers.add_parser(
        "session",
        help="Manage Sessions, workspace files, terminal execution, sharing, and diagnostics.",
    )
    commands = group.add_subparsers(dest="session_command", required=True)

    listing = commands.add_parser("list", parents=[common], help="List Sessions.")
    listing.add_argument("--agent", help="Filter by Agent ID.")
    listing.add_argument("--runtime-status", help="Filter by runtime status (user list).")
    listing.add_argument("--all", action="store_true", help="List all platform Sessions (admin).")
    listing.add_argument("--since", help="Lower timestamp filter for --all.")
    listing.add_argument("--until", help="Upper timestamp filter for --all.")
    listing.add_argument("--page-size", type=int, help="Page size for --all.")
    add_pagination_flags(listing)
    listing.set_defaults(func=_cmd_list)

    get_cmd = commands.add_parser("get", parents=[common], help="Show Session details.")
    get_cmd.add_argument("session_id", help="Session ID.")
    get_cmd.add_argument("--admin", action="store_true", help="Use admin detail endpoint.")
    get_cmd.set_defaults(func=_cmd_get)

    rename = commands.add_parser("rename", parents=[common], help="Rename a Session.")
    rename.add_argument("session_id", help="Session ID.")
    rename.add_argument("--title", required=True, help="New Session title.")
    rename.set_defaults(func=_cmd_rename)

    archive = commands.add_parser("archive", parents=[common], help="Archive a Session.")
    archive.add_argument("session_id", help="Session ID.")
    archive.set_defaults(func=_cmd_post_action, action_path="archive")

    delete = commands.add_parser("delete", parents=[common], help="Delete a Session.")
    delete.add_argument("session_id", help="Session ID.")
    delete.add_argument("--yes", action="store_true", help="Confirm permanent deletion.")
    delete.set_defaults(func=_cmd_delete)

    recover = commands.add_parser("recover", parents=[common], help="Recover an interrupted Session.")
    recover.add_argument("session_id", help="Session ID.")
    recover.set_defaults(func=_cmd_post_action, action_path="recover")

    interrupt = commands.add_parser("interrupt", parents=[common], help="Interrupt the active turn.")
    interrupt.add_argument("session_id", help="Session ID.")
    interrupt.set_defaults(func=_cmd_post_action, action_path="interrupt")

    end_conv = commands.add_parser("end", parents=[common], help="End the conversation gracefully.")
    end_conv.add_argument("session_id", help="Session ID.")
    end_conv.set_defaults(func=_cmd_post_action, action_path="conversation/end")

    term_sbx = commands.add_parser(
        "terminate-sandbox", parents=[common], help="Terminate the Session's live sandbox."
    )
    term_sbx.add_argument("session_id", help="Session ID.")
    term_sbx.add_argument("--yes", action="store_true", help="Confirm sandbox termination.")
    term_sbx.set_defaults(func=_cmd_terminate_sandbox)

    perm = commands.add_parser(
        "permission-mode", parents=[common], help="Set the Session permission mode."
    )
    perm.add_argument("session_id", help="Session ID.")
    perm.add_argument("permission_mode", help="Permission mode declared by the engine.")
    perm.set_defaults(func=_cmd_permission_mode)

    mark_read = commands.add_parser("mark-read", parents=[common], help="Mark a Session as read.")
    mark_read.add_argument("session_id", help="Session ID.")
    mark_read.set_defaults(func=_cmd_post_action, action_path="read")

    send = commands.add_parser("send", parents=[common], help="Send an input to a Session.")
    send.add_argument("session_id", help="Session ID.")
    send.add_argument("content", nargs="?", default="", help="Message text. Optional with --attach.")
    add_attachment_flag(send)
    send.add_argument("--client-message-id", help="Optional deduplication identifier.")
    send.set_defaults(func=_cmd_send)

    attachment = commands.add_parser("attachment", parents=[common], help="Download a file a message sent.")
    attachment.add_argument("session_id", help="Session ID.")
    attachment.add_argument("attachment_id", help="Attachment ID, from the message's metadata.attachments.")
    attachment.add_argument("--dest", help="Local destination path or - for stdout.")
    attachment.set_defaults(func=_cmd_attachment)

    answer = commands.add_parser("answer", parents=[common], help="Answer a pending interaction.")
    answer.add_argument("session_id", help="Session ID.")
    answer.add_argument("interaction_id", help="Interaction ID.")
    ans_group = answer.add_mutually_exclusive_group(required=True)
    ans_group.add_argument("--decision", help="Tool approval decision (approve or reject).")
    ans_group.add_argument("--answer-json", help="Structured answer object as JSON.")
    answer.add_argument("--comment", help="Optional comment with --decision.")
    answer.set_defaults(func=_cmd_answer)

    stream = commands.add_parser("stream", parents=[common], help="Read Session SSE event stream.")
    stream.add_argument("session_id", help="Session ID.")
    stream.add_argument("--after-seq", type=int, default=-1, help="Replay events after sequence.")
    stream.add_argument("--limit", type=int, help="Stop after reading at most N events.")
    stream.set_defaults(func=_cmd_stream)

    messages = commands.add_parser("messages", parents=[common], help="List Session messages.")
    messages.add_argument("session_id", help="Session ID.")
    messages.add_argument("--before", help="Pagination cursor.")
    messages.add_argument("--limit", type=int, help="Maximum messages to return.")
    messages.set_defaults(func=_cmd_messages)

    proc_sum = commands.add_parser(
        "process-summary", parents=[common], help="Generate or retry a message process summary."
    )
    proc_sum.add_argument("session_id", help="Session ID.")
    proc_sum.add_argument("message_id", help="Message ID.")
    proc_sum.add_argument("--retry", action="store_true", help="Retry failed summary generation.")
    proc_sum.set_defaults(func=_cmd_process_summary)

    history = commands.add_parser("history", parents=[common], help="List Session history blocks.")
    history.add_argument("session_id", help="Session ID.")
    history.add_argument("--before", help="Pagination cursor.")
    history.add_argument("--limit", type=int, help="Maximum blocks.")
    history.add_argument("--admin", action="store_true", help="Use admin history endpoint.")
    history.set_defaults(func=_cmd_history)

    hblock = commands.add_parser("history-block", parents=[common], help="Inspect one history block.")
    hblock.add_argument("session_id", help="Session ID.")
    hblock.add_argument("block_id", help="History block ID.")
    hblock.add_argument("--cursor", help="Block item cursor.")
    hblock.add_argument("--admin", action="store_true", help="Use admin history endpoint.")
    hblock.set_defaults(func=_cmd_history_block)

    cruns = commands.add_parser("child-runs", parents=[common], help="List Session child runs.")
    cruns.add_argument("session_id", help="Session ID.")
    cruns.add_argument("--admin", action="store_true", help="Use admin child-runs endpoint.")
    cruns.set_defaults(func=_cmd_child_runs)

    cmsgs = commands.add_parser(
        "child-run-messages", parents=[common], help="Inspect child run messages."
    )
    cmsgs.add_argument("session_id", help="Session ID.")
    cmsgs.add_argument("child_run_id", help="Child run ID.")
    cmsgs.add_argument("--admin", action="store_true", help="Use admin child-runs endpoint.")
    cmsgs.set_defaults(func=_cmd_child_run_messages)

    cstop = commands.add_parser("child-run-stop", parents=[common], help="Stop a child run.")
    cstop.add_argument("session_id", help="Session ID.")
    cstop.add_argument("child_run_id", help="Child run ID.")
    cstop.set_defaults(func=_cmd_child_run_stop)

    tstop = commands.add_parser("stop-task", parents=[common], help="Stop a background task.")
    tstop.add_argument("session_id", help="Session ID.")
    tstop.add_argument("task_id", help="Background task ID.")
    tstop.set_defaults(func=_cmd_stop_task)

    fchanges = commands.add_parser(
        "file-changes", parents=[common], help="Read recorded workspace file changes."
    )
    fchanges.add_argument("session_id", help="Session ID.")
    fchanges.add_argument("--after-seq", type=int, help="Sequence cursor.")
    fchanges.set_defaults(func=_cmd_file_changes)

    files = commands.add_parser("files", help="Inspect and modify Session workspace files.")
    fcmds = files.add_subparsers(dest="session_files_command", required=True)
    flist = fcmds.add_parser("list", parents=[common], help="List workspace directory entries.")
    flist.add_argument("session_id", help="Session ID.")
    flist.add_argument("--path", help="Directory inside workspace.")
    flist.set_defaults(func=_cmd_files_list)

    fprev = fcmds.add_parser("preview", parents=[common], help="Preview a workspace file.")
    fprev.add_argument("session_id", help="Session ID.")
    fprev.add_argument("path", help="Workspace file path.")
    fprev.set_defaults(func=_cmd_files_preview)

    fdown = fcmds.add_parser("download", parents=[common], help="Download a workspace file.")
    fdown.add_argument("session_id", help="Session ID.")
    fdown.add_argument("path", help="Workspace file path.")
    fdown.add_argument("--dest", help="Local destination path or - for stdout.")
    fdown.set_defaults(func=_cmd_files_download)

    fup = fcmds.add_parser("upload", parents=[common], help="Upload local files into workspace.")
    fup.add_argument("session_id", help="Session ID.")
    fup.add_argument("local_files", nargs="+", help="Local file path(s) to upload.")
    fup.add_argument("--path", default="", help="Destination directory inside workspace.")
    fup.set_defaults(func=_cmd_files_upload)

    fmkdir = fcmds.add_parser("mkdir", parents=[common], help="Create a directory in workspace.")
    fmkdir.add_argument("session_id", help="Session ID.")
    fmkdir.add_argument("path", help="Directory path to create.")
    fmkdir.set_defaults(func=_cmd_files_mkdir)

    fmove = fcmds.add_parser("move", parents=[common], help="Move or rename a workspace path.")
    fmove.add_argument("session_id", help="Session ID.")
    fmove.add_argument("src_path", help="Source path.")
    fmove.add_argument("dest_path", help="Destination path.")
    fmove.set_defaults(func=_cmd_files_move)

    fdel = fcmds.add_parser("delete", parents=[common], help="Delete workspace files/dirs.")
    fdel.add_argument("session_id", help="Session ID.")
    fdel.add_argument("paths", nargs="+", help="Workspace paths to delete.")
    fdel.add_argument("--yes", action="store_true", help="Confirm deletion.")
    fdel.set_defaults(func=_cmd_files_delete)

    exec_cmd = commands.add_parser(
        "exec", parents=[common], help="Run a shell command in the Session's terminal."
    )
    exec_cmd.add_argument("session_id", help="Session ID.")
    exec_cmd.add_argument("cmd", help="Shell command string.")
    exec_cmd.add_argument("--cwd", help="Working directory inside the workspace.")
    exec_cmd.set_defaults(func=_cmd_exec)

    tfollow = commands.add_parser(
        "terminal-follow", parents=[common], help="Follow an active or recorded terminal command."
    )
    tfollow.add_argument("session_id", help="Session ID.")
    tfollow.add_argument("--command-id", help="Recorded command ID.")
    tfollow.add_argument("--after-seq", type=int, default=-1, help="Replay after sequence.")
    tfollow.set_defaults(func=_cmd_terminal_follow)

    tintr = commands.add_parser(
        "terminal-interrupt", parents=[common], help="Interrupt the running terminal command."
    )
    tintr.add_argument("session_id", help="Session ID.")
    tintr.set_defaults(func=_cmd_post_action, action_path="terminal/interrupt")

    share = commands.add_parser("share", help="Manage and read Session share links.")
    scmds = share.add_subparsers(dest="session_share_command", required=True)
    sshow = scmds.add_parser("show", parents=[common], help="Inspect share link of a Session.")
    sshow.add_argument("session_id", help="Session ID.")
    sshow.set_defaults(func=_cmd_share_show)

    screate = scmds.add_parser("create", parents=[common], help="Create or update share link.")
    screate.add_argument("session_id", help="Session ID.")
    screate.add_argument("--allow-download", action="store_true", help="Allow file downloads.")
    screate.add_argument("--expires-in", type=int, help="Expiry lifetime in seconds.")
    screate.set_defaults(func=_cmd_share_create)

    sdel = scmds.add_parser("delete", parents=[common], help="Revoke a Session share link.")
    sdel.add_argument("session_id", help="Session ID.")
    sdel.add_argument("--yes", action="store_true", help="Confirm share revocation.")
    sdel.set_defaults(func=_cmd_share_delete)

    sinsp = scmds.add_parser("inspect", parents=[common], help="Read public share metadata.")
    sinsp.add_argument("share_token", help="Share token.")
    sinsp.set_defaults(func=_cmd_share_public, share_op="meta")

    smsgs = scmds.add_parser("messages", parents=[common], help="Read shared Session messages.")
    smsgs.add_argument("share_token", help="Share token.")
    smsgs.add_argument("--before", help="Cursor.")
    smsgs.add_argument("--limit", type=int, help="Limit.")
    smsgs.set_defaults(func=_cmd_share_public, share_op="messages")

    sfiles = scmds.add_parser("files", parents=[common], help="List shared Session files.")
    sfiles.add_argument("share_token", help="Share token.")
    sfiles.add_argument("--path", help="Directory path.")
    sfiles.set_defaults(func=_cmd_share_public, share_op="files")

    sdown = scmds.add_parser("download", parents=[common], help="Download a shared Session file.")
    sdown.add_argument("share_token", help="Share token.")
    sdown.add_argument("path", help="File path.")
    sdown.add_argument("--dest", help="Local destination path or -.")
    sdown.set_defaults(func=_cmd_share_download)

    shist = scmds.add_parser("history", parents=[common], help="Read shared Session history blocks.")
    shist.add_argument("share_token", help="Share token.")
    shist.add_argument("--before", help="Cursor.")
    shist.add_argument("--limit", type=int, help="Limit.")
    shist.set_defaults(func=_cmd_share_public, share_op="history")

    shblk = scmds.add_parser("history-block", parents=[common], help="Read one shared history block.")
    shblk.add_argument("share_token", help="Share token.")
    shblk.add_argument("block_id", help="History block ID.")
    shblk.add_argument("--cursor", help="Cursor.")
    shblk.set_defaults(func=_cmd_share_public, share_op="history_block")

    ua = commands.add_parser("user-action", help="Inspect or complete Session user actions.")
    uacmds = ua.add_subparsers(dest="session_ua_command", required=True)
    uashow = uacmds.add_parser("show", parents=[common], help="Show pending action.")
    uashow.add_argument("session_id", help="Session ID.")
    uashow.set_defaults(func=_cmd_user_action)
    uadone = uacmds.add_parser("complete", parents=[common], help="Complete action.")
    uadone.add_argument("session_id", help="Session ID.")
    uadone.add_argument("--action-id", required=True, help="Action ID.")
    uadone.set_defaults(func=_cmd_user_action)

    browser = commands.add_parser("browser", parents=[common], help="Start/fetch Session browser info.")
    browser.add_argument("session_id", help="Session ID.")
    browser.set_defaults(func=_cmd_post_action, action_path="browser")

    webshell = commands.add_parser("webshell", parents=[common], help="Read Session webshell endpoint.")
    webshell.add_argument("session_id", help="Session ID.")
    webshell.set_defaults(func=_cmd_webshell)

    kill = commands.add_parser("kill", parents=[common], help="Force-kill a Session (admin).")
    kill.add_argument("session_id", help="Session ID.")
    kill.add_argument("--yes", action="store_true", help="Confirm force-kill.")
    kill.set_defaults(func=_cmd_admin_kill)

    evict = commands.add_parser("evict-runtime", parents=[common], help="Evict Session runtime (admin).")
    evict.add_argument("session_id", help="Session ID.")
    evict.set_defaults(func=_cmd_admin_post, admin_op="evict-runtime")

    trace = commands.add_parser("trace", parents=[common], help="Inspect Session LLM trace (admin).")
    trace.add_argument("session_id", help="Session ID.")
    trace.add_argument("--response-id", help="Specific response ID.")
    trace.add_argument("--message-limit", type=int, help="Message limit.")
    trace.add_argument("--part-limit", type=int, help="Part limit.")
    trace.set_defaults(func=_cmd_admin_trace)

    transcript = commands.add_parser(
        "transcript", parents=[common], help="Fetch Session transcripts (admin)."
    )
    transcript.add_argument("session_id", help="Session ID.")
    transcript.set_defaults(func=_cmd_admin_transcript)

    transcripts = commands.add_parser(
        "transcripts", parents=[common], help="Export batch transcripts (admin)."
    )
    transcripts.add_argument("--agent", help="Agent ID filter.")
    transcripts.add_argument("--since", help="Start timestamp.")
    transcripts.add_argument("--until", help="End timestamp.")
    transcripts.add_argument("--dest", help="Write tarball/stream to local file.")
    transcripts.set_defaults(func=_cmd_admin_transcripts)

    himport = commands.add_parser(
        "history-import", parents=[common], help="Import messages into a Session (admin)."
    )
    himport.add_argument("session_id", help="Session ID.")
    himport.add_argument("--file", required=True, metavar="PATH", help="JSON messages list/object file or -.")
    himport.set_defaults(func=_cmd_admin_history_import)

    models_cmd = commands.add_parser("models", parents=[common], help="List switchable models for a Session.")
    models_cmd.add_argument("session_id", help="Session ID.")
    models_cmd.set_defaults(func=_cmd_session_models)

    set_model = commands.add_parser("set-model", parents=[common], help="Switch a Session's active model.")
    set_model.add_argument("session_id", help="Session ID.")
    set_model.add_argument("model_name", help="Target model ID.")
    set_model.set_defaults(func=_cmd_session_set_model)

    mcp_cred = commands.add_parser("mcp-credential", help="Manage per-Session remote MCP credentials.")
    mcmds = mcp_cred.add_subparsers(dest="session_mcp_cred_command", required=True)
    mclist = mcmds.add_parser("list", parents=[common], help="List MCP credential bindings for a Session.")
    mclist.add_argument("session_id", help="Session ID.")
    mclist.set_defaults(func=_cmd_mcp_cred_list)
    mcset = mcmds.add_parser("set", parents=[common], help="Set or update one MCP credential binding.")
    mcset.add_argument("session_id", help="Session ID.")
    mcset.add_argument("server_name", help="Remote MCP server name.")
    mcset.add_argument("--from-file", required=True, metavar="PATH", help="JSON credential payload file or -.")
    mcset.set_defaults(func=_cmd_mcp_cred_set)
    mcdel = mcmds.add_parser("delete", parents=[common], help="Delete one MCP credential binding.")
    mcdel.add_argument("session_id", help="Session ID.")
    mcdel.add_argument("server_name", help="Remote MCP server name.")
    mcdel.add_argument("--yes", action="store_true", help="Confirm deletion.")
    mcdel.set_defaults(func=_cmd_mcp_cred_delete)


def _cmd_session_models(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/sessions/{_sid(args)}/models")
    items = as_items(payload)
    emit(payload, output=args.output, table=items)
    return EXIT_OK


def _cmd_session_set_model(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/model",
            json={"model_name": args.model_name},
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_mcp_cred_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/sessions/{_sid(args)}/mcp-credentials")
    items = as_items(payload)
    emit(payload, output=args.output, table=items)
    return EXIT_OK


def _cmd_mcp_cred_set(args: argparse.Namespace) -> int:
    body = read_json_value_source(args.from_file, label="MCP credential")
    if not isinstance(body, Mapping):
        raise CliError("credential payload must be a JSON object", exit_code=EXIT_USAGE)
    server = quote(str(args.server_name), safe="")
    with _client(args) as client:
        payload = client.put(
            f"/api/v1/sessions/{_sid(args)}/mcp-credentials/{server}",
            json=dict(body),
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_mcp_cred_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete MCP credential {args.server_name!r}")
    server = quote(str(args.server_name), safe="")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/sessions/{_sid(args)}/mcp-credentials/{server}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(resolve_endpoint(endpoint=args.endpoint, token=args.token))


def _sid(args: argparse.Namespace) -> str:
    return quote(str(args.session_id), safe="")


def _cmd_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        if args.all:
            params = build_params(
                {
                    "page": args.page,
                    "page_size": args.page_size,
                    "agent_id": args.agent,
                    "since": args.since,
                    "until": args.until,
                }
            )
            payload = client.get("/api/v1/admin/sessions/all", params=params or None)
        else:
            params = build_params(
                {
                    "page": args.page,
                    "limit": args.limit,
                    "cursor": args.cursor,
                    "agent_id": args.agent,
                    "runtime_status": args.runtime_status,
                }
            )
            payload = client.get("/api/v1/sessions", params=params or None)
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_SESSION_COLUMNS)
    return EXIT_OK


def _cmd_get(args: argparse.Namespace) -> int:
    path = (
        f"/api/v1/admin/sessions/{_sid(args)}/detail"
        if args.admin
        else f"/api/v1/sessions/{_sid(args)}"
    )
    with _client(args) as client:
        payload = client.get(path)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_SESSION_COLUMNS)
    return EXIT_OK


def _cmd_rename(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.patch(f"/api/v1/sessions/{_sid(args)}", json={"title": args.title})
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows, columns=_SESSION_COLUMNS)
    return EXIT_OK


def _cmd_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete session {args.session_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/sessions/{_sid(args)}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_post_action(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(f"/api/v1/sessions/{_sid(args)}/{args.action_path}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_terminate_sandbox(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"terminate sandbox for session {args.session_id!r}")
    with _client(args) as client:
        payload = client.post(f"/api/v1/sessions/{_sid(args)}/sandbox/terminate")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_permission_mode(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/permission-mode",
            json={"permission_mode": args.permission_mode},
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_send(args: argparse.Namespace) -> int:
    files = input_files(args.content, args.attach)
    body: dict[str, Any] = {}
    if args.client_message_id is not None:
        body["client_message_id"] = args.client_message_id
    with _client(args) as client:
        body.update(input_message(client, _sid(args), args.content, files))
        payload = client.post(f"/api/v1/sessions/{_sid(args)}/inputs", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_answer(args: argparse.Namespace) -> int:
    if args.answer_json is not None:
        ans = parse_json_object(args.answer_json, label="--answer-json")
    else:
        ans = {"decision": args.decision}
        if args.comment is not None:
            ans["comment"] = args.comment
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/interactions/{quote(args.interaction_id, safe='')}/answer",
            json={"answer": ans},
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_stream(args: argparse.Namespace) -> int:
    events: list[dict[str, Any]] = []
    with _client(args) as client:
        for event_name, data_text in client.stream_sse(
            "GET",
            f"/api/v1/sessions/{_sid(args)}/stream",
            params={"after_seq": args.after_seq},
        ):
            try:
                parsed: Any = json.loads(data_text)
            except ValueError:
                parsed = data_text
            events.append({"event": event_name, "data": parsed})
            if args.limit is not None and len(events) >= args.limit:
                break
    emit({"session_id": args.session_id, "events": events}, output=args.output)
    return EXIT_OK


def _cmd_messages(args: argparse.Namespace) -> int:
    params = build_params({"before": args.before, "limit": args.limit})
    with _client(args) as client:
        payload = client.get(f"/api/v1/sessions/{_sid(args)}/messages", params=params or None)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_process_summary(args: argparse.Namespace) -> int:
    params = {"retry": "true"} if args.retry else None
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/messages/{quote(args.message_id, safe='')}/process-summary",
            params=params,
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_history(args: argparse.Namespace) -> int:
    params = build_params({"before": args.before, "limit": args.limit})
    base = "/api/v1/admin/sessions" if args.admin else "/api/v1/sessions"
    with _client(args) as client:
        payload = client.get(f"{base}/{_sid(args)}/history-blocks", params=params or None)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_history_block(args: argparse.Namespace) -> int:
    params = build_params({"cursor": args.cursor})
    base = "/api/v1/admin/sessions" if args.admin else "/api/v1/sessions"
    with _client(args) as client:
        payload = client.get(
            f"{base}/{_sid(args)}/history-blocks/{quote(args.block_id, safe='')}",
            params=params or None,
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_child_runs(args: argparse.Namespace) -> int:
    base = "/api/v1/admin/sessions" if args.admin else "/api/v1/sessions"
    with _client(args) as client:
        payload = client.get(f"{base}/{_sid(args)}/child-runs")
    items = as_items(payload)
    emit(payload, output=args.output, table=items)
    return EXIT_OK


def _cmd_child_run_messages(args: argparse.Namespace) -> int:
    base = "/api/v1/admin/sessions" if args.admin else "/api/v1/sessions"
    with _client(args) as client:
        payload = client.get(
            f"{base}/{_sid(args)}/child-runs/{quote(args.child_run_id, safe='')}/messages"
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_child_run_stop(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/child-runs/{quote(args.child_run_id, safe='')}/stop"
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_stop_task(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/background-tasks/{quote(args.task_id, safe='')}/stop"
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_file_changes(args: argparse.Namespace) -> int:
    params = build_params({"after_seq": args.after_seq})
    with _client(args) as client:
        payload = client.get(f"/api/v1/sessions/{_sid(args)}/file-changes", params=params or None)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_files_list(args: argparse.Namespace) -> int:
    body = {"path": args.path} if args.path is not None else {}
    with _client(args) as client:
        payload = client.post(f"/api/v1/sessions/{_sid(args)}/files/list", json=body)
    items = as_items(payload)
    emit(payload, output=args.output, table=items, columns=_FILE_COLUMNS)
    return EXIT_OK


def _cmd_files_preview(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/files/preview",
            json={"path": args.path},
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _write_download(content: bytes, dest: str | None, suggested_name: str | None, fallback_path: str) -> str:
    if dest == "-":
        sys.stdout.buffer.write(content)
        sys.stdout.buffer.flush()
        return "-"
    target = Path(dest or suggested_name or Path(fallback_path).name or "download.bin")
    target.write_bytes(content)
    return str(target)


def _cmd_files_download(args: argparse.Namespace) -> int:
    with _client(args) as client:
        content, suggested = client.get_bytes(
            f"/api/v1/sessions/{_sid(args)}/files/download",
            params={"path": args.path},
        )
    saved = _write_download(content, args.dest, suggested, args.path)
    if saved != "-":
        result = {"path": args.path, "saved_to": saved, "bytes": len(content)}
        emit(result, output=args.output, table=[result])
    return EXIT_OK


def _cmd_attachment(args: argparse.Namespace) -> int:
    with _client(args) as client:
        content, suggested = client.get_bytes(
            f"/api/v1/sessions/{_sid(args)}/attachments/{quote(args.attachment_id, safe='')}",
        )
    saved = _write_download(content, args.dest, suggested, args.attachment_id)
    if saved != "-":
        result = {"attachment_id": args.attachment_id, "saved_to": saved, "bytes": len(content)}
        emit(result, output=args.output, table=[result])
    return EXIT_OK


def _cmd_files_upload(args: argparse.Namespace) -> int:
    files: list[tuple[str, tuple[str, bytes, str]]] = []
    for raw in args.local_files:
        p = Path(raw)
        if not p.is_file():
            raise CliError(f"local file not found: {raw}", exit_code=EXIT_USAGE)
        files.append(("files", (p.name, p.read_bytes(), "application/octet-stream")))
    with _client(args) as client:
        payload = client.post_multipart(
            f"/api/v1/sessions/{_sid(args)}/files/upload",
            files=files,
            data={"path": args.path},
        )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_files_mkdir(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(f"/api/v1/sessions/{_sid(args)}/files/mkdir", json={"path": args.path})
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_files_move(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/files/move",
            json={"src_path": args.src_path, "dest_path": args.dest_path},
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_files_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"delete workspace files in {args.session_id!r}")
    with _client(args) as client:
        payload = client.post(
            f"/api/v1/sessions/{_sid(args)}/files/delete",
            json={"paths": list(args.paths)},
        )
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _consume_terminal_sse(client: ApiClient, method: str, path: str, *, json_body: Any = None, params: dict[str, Any] | None = None, output: str) -> int:
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    command_id: str | None = None
    cwd: str | None = None
    exit_code: int | None = None

    for event_name, data_text in client.stream_sse(
        method, path, json=json_body, params=params
    ):
        try:
            payload = json.loads(data_text)
        except ValueError:
            payload = {"text": data_text}
        if not isinstance(payload, Mapping):
            payload = {"value": payload}
        if event_name == "ack":
            command_id = str(payload.get("command_id") or "") or command_id
        elif event_name == "stdout":
            chunk = str(payload.get("data") or payload.get("text") or payload.get("chunk") or "")
            stdout_parts.append(chunk)
            if output != FORMAT_JSON:
                sys.stdout.write(chunk)
        elif event_name == "stderr":
            chunk = str(payload.get("data") or payload.get("text") or payload.get("chunk") or "")
            stderr_parts.append(chunk)
            if output != FORMAT_JSON:
                sys.stderr.write(chunk)
        elif event_name == "cwd":
            cwd = str(payload.get("cwd") or "")
        elif event_name == "exit":
            raw_code = payload.get("exit_code")
            if raw_code is None:
                raw_code = payload.get("code")
            if isinstance(raw_code, int):
                exit_code = raw_code

    if output == FORMAT_JSON:
        emit(
            {
                "command_id": command_id,
                "cwd": cwd,
                "exit_code": exit_code,
                "stdout": "".join(stdout_parts),
                "stderr": "".join(stderr_parts),
            },
            output=output,
        )
    if exit_code is not None and exit_code != 0:
        return EXIT_FAILED
    return EXIT_OK


def _cmd_exec(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {"command": args.cmd}
    if args.cwd is not None:
        body["cwd"] = args.cwd
        body["working_directory"] = args.cwd
    with _client(args) as client:
        return _consume_terminal_sse(
            client,
            "POST",
            f"/api/v1/sessions/{_sid(args)}/terminal/stream",
            json_body=body,
            output=args.output,
        )


def _cmd_terminal_follow(args: argparse.Namespace) -> int:
    params = build_params({"command_id": args.command_id, "after_seq": args.after_seq})
    with _client(args) as client:
        return _consume_terminal_sse(
            client,
            "GET",
            f"/api/v1/sessions/{_sid(args)}/terminal/stream",
            params=params or None,
            output=args.output,
        )


def _cmd_share_show(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/sessions/{_sid(args)}/share")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_share_create(args: argparse.Namespace) -> int:
    body: dict[str, Any] = {"allow_download": bool(args.allow_download)}
    if args.expires_in is not None:
        body["expires_in_seconds"] = args.expires_in
    with _client(args) as client:
        payload = client.post(f"/api/v1/sessions/{_sid(args)}/share", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_share_delete(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"revoke share link for session {args.session_id!r}")
    with _client(args) as client:
        payload = client.delete(f"/api/v1/sessions/{_sid(args)}/share")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_share_public(args: argparse.Namespace) -> int:
    tok = quote(str(args.share_token), safe="")
    with _client(args) as client:
        if args.share_op == "meta":
            payload = client.get(f"/api/v1/share/{tok}")
        elif args.share_op == "messages":
            payload = client.get(
                f"/api/v1/share/{tok}/messages",
                params=build_params({"before": args.before, "limit": args.limit}) or None,
            )
        elif args.share_op == "files":
            payload = client.get(
                f"/api/v1/share/{tok}/files/list",
                params=build_params({"path": args.path}) or None,
            )
        elif args.share_op == "history":
            payload = client.get(
                f"/api/v1/share/{tok}/history-blocks",
                params=build_params({"before": args.before, "limit": args.limit}) or None,
            )
        else:
            payload = client.get(
                f"/api/v1/share/{tok}/history-blocks/{quote(str(args.block_id), safe='')}",
                params=build_params({"cursor": args.cursor}) or None,
            )
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_share_download(args: argparse.Namespace) -> int:
    tok = quote(str(args.share_token), safe="")
    with _client(args) as client:
        content, suggested = client.get_bytes(
            f"/api/v1/share/{tok}/files/download",
            params={"path": args.path},
        )
    saved = _write_download(content, args.dest, suggested, args.path)
    if saved != "-":
        result = {"path": args.path, "saved_to": saved, "bytes": len(content)}
        emit(result, output=args.output, table=[result])
    return EXIT_OK


def _cmd_user_action(args: argparse.Namespace) -> int:
    path = f"/api/v1/sessions/{_sid(args)}/user-action"
    with _client(args) as client:
        if args.session_ua_command == "complete":
            payload = client.post(path, json={"action_id": args.action_id})
        else:
            payload = client.get(path)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_webshell(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/sessions/{_sid(args)}/webshell")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_admin_kill(args: argparse.Namespace) -> int:
    require_confirmation(args.yes, action=f"force-kill session {args.session_id!r}")
    with _client(args) as client:
        payload = client.post(f"/api/v1/admin/sessions/{_sid(args)}/kill")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_admin_post(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.post(f"/api/v1/admin/sessions/{_sid(args)}/{args.admin_op}")
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


def _cmd_admin_trace(args: argparse.Namespace) -> int:
    params = build_params(
        {
            "response_id": args.response_id,
            "message_limit": args.message_limit,
            "part_limit": args.part_limit,
        }
    )
    with _client(args) as client:
        payload = client.get(f"/api/v1/admin/sessions/{_sid(args)}/trace", params=params or None)
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_admin_transcript(args: argparse.Namespace) -> int:
    with _client(args) as client:
        payload = client.get(f"/api/v1/admin/sessions/{_sid(args)}/transcript")
    emit(payload, output=args.output)
    return EXIT_OK


def _cmd_admin_transcripts(args: argparse.Namespace) -> int:
    params = build_params({"agent_id": args.agent, "since": args.since, "until": args.until})
    with _client(args) as client:
        content, suggested = client.get_bytes("/api/v1/admin/sessions/transcripts", params=params or None)
    if args.dest:
        saved = _write_download(content, args.dest, suggested, "transcripts.tar")
        if saved != "-":
            res = {"saved_to": saved, "bytes": len(content)}
            emit(res, output=args.output, table=[res])
        return EXIT_OK
    emit(
        {"bytes": len(content), "filename": suggested, "preview": content[:512].decode("utf-8", errors="replace")},
        output=args.output,
    )
    return EXIT_OK


def _cmd_admin_history_import(args: argparse.Namespace) -> int:
    raw = read_json_value_source(args.file, label="history-import JSON")
    body = raw if isinstance(raw, Mapping) and "messages" in raw else {"messages": raw}
    with _client(args) as client:
        payload = client.post(f"/api/v1/admin/sessions/{_sid(args)}/history-import", json=body)
    rows = [payload] if isinstance(payload, Mapping) else []
    emit(payload, output=args.output, table=rows)
    return EXIT_OK


__all__ = ["register"]
