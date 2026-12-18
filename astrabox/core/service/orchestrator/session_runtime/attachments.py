"""Files a message carries, from the endpoint that took them to the engine.

An endpoint stages each file (``InputAttachmentRepository.stage``) before it
sends the message that names it: the Satori server when its caller uploads,
a channel when it fetches what a platform message carried, the console and
the API when a person attaches one. Accepting the input binds the staged files
to it in the same transaction; the input keeps the sender's words, and
history shows its files beside them.

The reader delivers the files before it hands the input to the engine, the
first moment the box is certain to exist (:func:`deliver_attachments`). Every
file is written into the workspace, where the agent's tools can work on it, and
a block of its own names each file's path. A file the engine reads natively
(its declared content types and limits) and small enough to keep in its
transcript is also sent inside the message, so the model sees it without
opening it. The sender's words travel unchanged in their own block: the
engine's transcript records what the person wrote, not the platform's note.
"""

from __future__ import annotations

import base64
import dataclasses
import posixpath
import re
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import IO, Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.errors import APIError
from astrabox.config.settings import MAX_ATTACHMENT_BYTES as MAX_ATTACHMENT_BYTES
from astrabox.config.settings import MAX_ATTACHMENTS as MAX_ATTACHMENTS
from astrabox.core.service.orchestrator.engine.runtime import RuntimeInput
from astrabox.core.service.orchestrator.session_runtime.reader import InputPreparationRefused
from astrabox.persistence.repository.input_attachment_repository import InputAttachmentRepository

logger = get_logger(__name__)

#: How long a staged file waits for the message that sends it.
STAGED_TTL = timedelta(minutes=15)
#: Workspace directory, relative to the workspace root, that holds each input's files.
UPLOADS_DIR = "uploads"
#: The largest file sent inside its message, and the most a message sends that
#: way. Those bytes stay in the engine's own transcript, which the store keeps
#: an entry per row: larger files reach the engine through the workspace only.
INLINE_FILE_BYTES = 5 * 1024 * 1024
INLINE_MESSAGE_BYTES = 8 * 1024 * 1024
#: Bytes of one file held in memory while it is written into the workspace.
_SPOOL_BYTES = 8 * 1024 * 1024

IMAGE = "image"
FILE = "file"
#: Image types a page renders without running anything the file says.
DISPLAYABLE_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


def console_attachment_scope(session_id: str) -> str:
    """The scope a file uploaded for a message of the conversation is staged under."""
    return f"session:{session_id}"


@dataclass(frozen=True)
class SentAttachment:
    """A staged file a message carries, and whether it sends the file as an image."""

    attachment_id: str
    kind: str = FILE

    def __post_init__(self) -> None:
        if self.kind not in (IMAGE, FILE):
            raise ValueError(f"attachment kind must be {IMAGE!r} or {FILE!r}")


_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def image_media_type(data: bytes) -> str | None:
    """The image type the bytes are, among those an image content block accepts."""
    for signature, media_type in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return media_type
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def require_attachment_size(name: str, size: int, *, max_bytes: int = MAX_ATTACHMENT_BYTES) -> None:
    if size > max_bytes:
        raise APIError(
            code="INPUT_ATTACHMENT_TOO_LARGE", status_code=413,
            message=f"{name} is {size} bytes, above the {max_bytes}-byte attachment limit",
        )


def attachment_name(raw: str | None, *, fallback: str) -> str:
    """A file name safe as one workspace path segment."""
    name = posixpath.basename(str(raw or "").replace("\\", "/")).strip()
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    return name if name not in {"", ".", ".."} else fallback


def workspace_names(names: Sequence[str]) -> list[str]:
    """Each file's name in its input's directory; a repeated name gets a counter."""
    taken: set[str] = set()
    unique: list[str] = []
    for name in names:
        stem, dot, extension = name.rpartition(".")
        if not dot or not stem:
            stem, extension = name, ""
        candidate, counter = name, 1
        while candidate in taken:
            counter += 1
            candidate = f"{stem} ({counter}).{extension}" if extension else f"{stem} ({counter})"
        taken.add(candidate)
        unique.append(candidate)
    return unique


def attachment_directory(input_id: str) -> str:
    return f"{UPLOADS_DIR}/{input_id}"


def attachment_paths(rows: Sequence[Mapping[str, Any]], input_id: str) -> list[str]:
    """Each of an input's files' workspace path, relative to the workspace root, in the order sent."""
    return [
        f"{attachment_directory(input_id)}/{name}"
        for name in workspace_names([str(row["name"]) for row in rows])
    ]


async def name_input_files(
    repository: InputAttachmentRepository, session_id: str, inputs: Sequence[dict[str, Any]],
) -> None:
    """Put each input's files on its history row (``attachments``), each with the workspace path it was written to."""
    carried = await repository.described_for_inputs(session_id, [str(row["input_id"]) for row in inputs])
    for row in inputs:
        files = carried.get(str(row["input_id"]))
        if files:
            paths = attachment_paths(files, str(row["input_id"]))
            row["attachments"] = [file | {"path": path} for file, path in zip(files, paths, strict=True)]


def attachment_note(rows: Sequence[Mapping[str, Any]], input_id: str) -> str:
    """The platform's note naming where the workspace keeps each of an input's files.

    It is sent as a block beside the sender's words, never inside them, and
    says itself that it comes from the platform.
    """
    lines = ["<attached_files>", "The user attached these files to the message; AstraBox saved them in your workspace:"]
    for path, row in zip(attachment_paths(rows, input_id), rows, strict=True):
        lines.append(f"- {path} ({row['media_type']}, {row['size']} bytes)")
    lines.append("</attached_files>")
    return "\n".join(lines)


WorkspaceWriter = Callable[..., Awaitable[list[str]]]


@dataclass(frozen=True)
class _Inline:
    row: Mapping[str, Any]
    name: str
    block_type: str
    media_type: str
    data: bytes


async def _inline_files(
    rows: Sequence[Mapping[str, Any]], names: Sequence[str], capabilities: Any,
    repository: InputAttachmentRepository,
) -> list[_Inline]:
    """The files to also send inside the message: what the engine declares it reads, within its limits and the platform's."""
    from astrabox.core.service.orchestrator.engine.input_content import attachment_block_type

    if not isinstance(capabilities, dict) or not isinstance(capabilities.get("input_content_types"), list):
        return []
    limits = capabilities.get("input_content_limits") or {}
    counts: dict[str, int] = {}
    totals: dict[str, int] = {}
    total = 0
    chosen: list[_Inline] = []
    for row, name in zip(rows, names, strict=True):
        size = int(row["size"])
        if size > INLINE_FILE_BYTES or total + size > INLINE_MESSAGE_BYTES:
            continue
        data: bytes | None = None
        media_type = str(row["media_type"] or "").split(";", 1)[0].strip().lower()
        if row.get("kind") == IMAGE or media_type.startswith("image/"):
            # Only the bytes say which image it is; a declared type is a guess.
            data = await repository.read_all(str(row["attachment_id"]))
            media_type = image_media_type(data) or media_type
        try:
            block_type, block_media_type = attachment_block_type(media_type, capabilities=capabilities)
        except ValueError:
            continue
        rule = limits.get(block_type) if isinstance(limits.get(block_type), dict) else {}
        max_bytes, max_count, max_total = rule.get("max_bytes"), rule.get("max_count"), rule.get("max_total_bytes")
        if (
            (isinstance(max_bytes, int) and size > max_bytes)
            or (isinstance(max_count, int) and counts.get(block_type, 0) + 1 > max_count)
            or (isinstance(max_total, int) and totals.get(block_type, 0) + size > max_total)
            or (block_type == "image" and not size)
        ):
            continue
        if data is None:
            data = await repository.read_all(str(row["attachment_id"]))
        counts[block_type] = counts.get(block_type, 0) + 1
        totals[block_type] = totals.get(block_type, 0) + size
        total += size
        chosen.append(_Inline(row, name, block_type, block_media_type, data))
    return chosen


def _content_block(inline: _Inline) -> dict[str, Any]:
    source = {"type": "base64", "media_type": inline.media_type, "data": base64.b64encode(inline.data).decode("ascii")}
    return {"type": inline.block_type, "filename": inline.name, "source": source}


async def _spooled(repository: InputAttachmentRepository, attachment_id: str) -> IO[bytes]:
    spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES)
    try:
        async for piece in repository.read(attachment_id):
            spool.write(piece)
        spool.seek(0)
    except BaseException:
        spool.close()
        raise
    return spool


async def deliver_attachments(
    session: dict[str, Any], item: RuntimeInput, *, repository: InputAttachmentRepository, write: WorkspaceWriter,
) -> RuntimeInput:
    """Write an input's files into the workspace before the engine reads it; the input to send.

    The input sent keeps its words unchanged in their own block, followed by
    the platform's note naming each file's workspace path and, as content
    blocks, the files the engine reads natively and that are small enough to
    send inside a message. A file that
    cannot be written refuses the input, which then fails with
    ``INPUT_ATTACHMENT_DELIVERY_FAILED``: the engine never reads a message
    naming a file that is not there.
    """
    rows = await repository.for_input(str(session["session_id"]), item.input_id)
    if not rows:
        return item
    names = workspace_names([str(row["name"]) for row in rows])
    files: list[tuple[str, int, IO[bytes]]] = []
    try:
        for name, row in zip(names, rows, strict=True):
            files.append((name, int(row["size"]), await _spooled(repository, str(row["attachment_id"]))))
        await write(session, directory=attachment_directory(item.input_id), files=files)
        inline = await _inline_files(rows, names, session.get("engine_capabilities"), repository)
    except Exception:
        logger.exception("attachment delivery failed session=%s input=%s", session.get("session_id"), item.input_id)
        raise InputPreparationRefused({
            "code": "INPUT_ATTACHMENT_DELIVERY_FAILED",
            "message": "the message's attachments could not be written into the workspace",
        }) from None
    finally:
        for _name, _size, spool in files:
            spool.close()
    if inline:
        await repository.mark_sent_inline([str(entry.row["attachment_id"]) for entry in inline])
    words = item.content_blocks or (({"type": "text", "text": item.content},) if item.content.strip() else ())
    note = {"type": "text", "text": attachment_note(rows, item.input_id)}
    return dataclasses.replace(item, content_blocks=(*words, note, *(_content_block(entry) for entry in inline)))


async def open_sent_file(
    user: Any, session_id: str, attachment_id: str, *, repository: InputAttachmentRepository,
) -> tuple[Any, str, str]:
    """A file a message of the Session sent, its media type and name, for a caller allowed to read the Session.

    Read from the store while it keeps the bytes (on the way to the workspace,
    or sent inside the message), else from the workspace, as an open download.
    """
    row = await repository.bound_file(session_id, attachment_id)
    if row is None:
        raise APIError(code="NOT_FOUND", message="Resource not found", status_code=404)
    media_type, name = str(row["media_type"]), str(row["name"])
    if await repository.stored(row):
        return repository.read(attachment_id), media_type, name
    from astrabox.core.service.orchestrator.service_registry import get_platform_service

    input_id = str(row["input_id"])
    siblings = await repository.for_input(session_id, input_id)
    paths = attachment_paths(siblings, input_id)
    path = paths[[str(item["attachment_id"]) for item in siblings].index(attachment_id)]
    download = await get_platform_service().download_session_file(user, session_id, path=f"/{path}")
    return download, media_type, name
