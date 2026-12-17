"""Map native A2A message parts to the same workspace attachments as a console turn."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import ContentTypeNotSupportedError, InvalidParamsError
from google.protobuf.json_format import MessageToDict, ParseDict

from astrabox.core.service.orchestrator.session_runtime.attachments import (
    FILE, IMAGE, MAX_ATTACHMENT_BYTES, MAX_ATTACHMENTS, STAGED_TTL,
    SentAttachment, attachment_directory, attachment_name, image_media_type, workspace_names,
)
from astrabox.deploy.public_path import public_path
from astrabox.persistence.repository.input_attachment_repository import InputAttachmentRepository


@dataclass(frozen=True)
class Incoming:
    text: str
    files: list[dict[str, Any]]
    request_data: dict[str, Any] | None


def _reference(url: str) -> str:
    """An HTTPS reference is passed as a link, never dereferenced by the platform."""
    try:
        parts = urlsplit(url)
        if (
            parts.scheme == "https" and parts.hostname and parts.username is None
            and parts.password is None and parts.port != 0 and "\\" not in url
            and url.isprintable() and not any(c.isspace() for c in url)
        ):
            return url
    except ValueError:
        pass
    raise InvalidParamsError(message="A file reference must be an HTTPS URL without credentials")


def _has_nul(value: Any) -> bool:
    """Postgres rejects NUL in JSON strings and keys, including nested metadata."""
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(key) or _has_nul(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_has_nul(item) for item in value)
    return False


def incoming(params: a2a.SendMessageRequest, *, origin: bool) -> Incoming:
    """Validate the entire message before reserving a task or opening a Session."""
    message = params.message
    words: list[str] = []
    files: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    for part in message.parts:
        mime = part.media_type.partition(";")[0].strip().lower()
        if part.media_type and (
            len(part.media_type.encode()) > 255 or not part.media_type.isprintable()
            or not re.fullmatch(r"[\w.+-]+/[\w.+-]+", mime, re.ASCII)
        ):
            raise ContentTypeNotSupportedError(message="Invalid mediaType")
        if part.HasField("raw"):
            if len(files) >= MAX_ATTACHMENTS or not 0 < len(part.raw) <= MAX_ATTACHMENT_BYTES:
                raise InvalidParamsError(message="Send at most 10 non-empty attachments of up to 25 MiB each")
            name = attachment_name(part.filename, fallback=f"attachment-{len(files) + 1}")
            if len(name.encode()) > 240:
                raise InvalidParamsError(message="Attachment filename too long")
            actual = image_media_type(part.raw)
            if mime in {"image/png", "image/jpeg", "image/gif", "image/webp"} and actual != mime:
                raise ContentTypeNotSupportedError(message="Image bytes do not match mediaType")
            media_type = mime or actual or "application/octet-stream"
            history.append({
                "file": len(files), "mediaType": media_type, "metadata": MessageToDict(part.metadata),
            })
            files.append({"name": name, "data": part.raw, "media_type": media_type})
            continue
        if part.HasField("text") and (not mime or mime.startswith("text/") or mime == "application/json"):
            words.append(part.text)
        elif part.HasField("data") and (not mime or mime == "application/json" or mime.endswith("+json")):
            words.append(json.dumps(MessageToDict(part.data), ensure_ascii=False, sort_keys=True))
        elif part.HasField("url"):
            words.append(_reference(part.url))
        else:
            raise ContentTypeNotSupportedError(message="Expected a text, JSON, raw file or HTTPS URL part")
        history.append(MessageToDict(part))
    text = "\n".join(words)
    if not files and not text.strip():
        raise InvalidParamsError(message="Task content must not be blank")
    if "\x00" in text:
        raise InvalidParamsError(message="NUL is not allowed in task text")
    # Keep the existing plain-text journal compact. Rich histories retain structure
    # and original caller text without duplicating file bytes or internal prompts.
    request_data = None
    if (
        origin or history != [{"text": text}] or params.metadata or message.metadata
        or message.reference_task_ids or message.extensions
    ):
        request_data = {
            "parts": history, "metadata": MessageToDict(message.metadata),
            "request_metadata": MessageToDict(params.metadata),
            "reference_task_ids": list(message.reference_task_ids),
            "extensions": list(message.extensions),
            "files": workspace_names([f["name"] for f in files]),
        }
        if _has_nul(request_data):
            raise InvalidParamsError(message="NUL is not allowed in message fields")
    return Incoming(text=text, files=files, request_data=request_data)


def input_history(row: dict[str, Any], sent: dict[str, Any]) -> a2a.Message:
    message = a2a.Message(
        message_id=str(row["message_id"]), context_id=str(row["context_id"]),
        task_id=str(row["reference_id"]), role=a2a.ROLE_USER,
    )
    data = row.get("request_data")
    if not data:
        message.parts.add(text=str(sent["content"]))
        return message
    message.reference_task_ids.extend(data["reference_task_ids"])
    message.extensions.extend(data["extensions"])
    if data["metadata"]:
        message.metadata.update(data["metadata"])
    for original in data["parts"]:
        if "file" in original:
            name = data["files"][original["file"]]
            path = f"{attachment_directory(sent['input_id'])}/{name}"
            sid = quote(str(row["session_id"]), safe="")
            download = public_path(f"/api/v1/sessions/{sid}/files/download")
            part = message.parts.add(
                url=download + "?" + urlencode({"path": path}),
                filename=name, media_type=original["mediaType"],
            )
            if original["metadata"]:
                part.metadata.update(original["metadata"])
        else:
            ParseDict(original, message.parts.add())
    return message


@asynccontextmanager
async def staged_files(
    files: list[dict[str, Any]], *, owner: str, task_id: str,
) -> AsyncIterator[list[SentAttachment]]:
    if not files:
        yield []
        return
    repo = InputAttachmentRepository()
    staging = asyncio.create_task(repo.stage_many([
        {**item, "owner_user_id": owner, "scope": task_id, "ttl": STAGED_TTL} for item in files
    ]))
    rows: list[dict[str, Any]] = []
    try:
        try:
            rows = await asyncio.shield(staging)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                rows = await staging
            raise
        yield [
            SentAttachment(
                str(row["attachment_id"]),
                IMAGE if item["media_type"] == image_media_type(item["data"]) else FILE,
            )
            for row, item in zip(rows, files, strict=True)
        ]
    finally:
        # Bound files survive. This removes only unused staging from this attempt
        # when two identical sends race, or acceptance is interrupted.
        if rows:
            await repo.discard_staged(
                [str(r["attachment_id"]) for r in rows], owner_user_id=owner, scope=task_id,
            )
