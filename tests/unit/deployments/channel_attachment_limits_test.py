"""File budgets across channel downloads, Session acceptance and workspace delivery."""

from __future__ import annotations

import asyncio
import hashlib
import io
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from sqlalchemy import event, select, update
from starlette.datastructures import UploadFile

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.common.utils.user_context import UserContext
from astrabox.config.settings import MAX_ATTACHMENT_BYTES, MAX_CHANNEL_MESSAGE_BYTES, get_settings
from astrabox.core.service.orchestrator import channel_ingress_service
from astrabox.core.service.orchestrator.engine.runtime import RuntimeInput
from astrabox.core.service.orchestrator.satori_service import SatoriService
from astrabox.core.service.orchestrator.session_runtime import attachments
from astrabox.core.service.orchestrator.session_runtime.attachments import STAGED_TTL, deliver_attachments
from astrabox.core.service.speech_input import speech_input_options
from astrabox.persistence.repository import input_attachment_repository
from astrabox.persistence.repository.input_attachment_repository import (
    InputAttachmentRepository, release_transit_bytes,
)
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.repository.session_runtime_repository import FactBatch, InputsAdmitted, SessionRuntimeRepository
from astrabox.persistence.sql import execute, fetch_all
from astrabox.persistence.sql.engine import get_engine
from astrabox.persistence.sql.models.sessions import InputAttachment, InputAttachmentChunk
from astrabox.seams.channel import ChannelAttachment, FetchedAttachment
from tests.unit._agent_ledger import create_agent
from tests.unit.deployments._channel_store import seed_binding
from tests.unit.deployments.channel_group_input_test import _FILE, _IMAGE, _MediaProvider, _group_agent, _message
from tests.unit.deployments.channel_spine_reliability_test import _authorization, _inputs, _observation, _run_spawned
from tests.unit.sessions.session_file_panel_transport_test import _Filesystem, _Service

_LIMIT = "ASTRABOX_CHANNEL_FILE_MAX_BYTES"
_FILES = InputAttachment.__table__.c
_CHUNKS = InputAttachmentChunk.__table__.c


@pytest.fixture
async def channel(database, monkeypatch):
    monkeypatch.delenv(_LIMIT, raising=False)
    get_settings.cache_clear()
    await seed_binding("wh-1")


@pytest.mark.parametrize("value", ["0", "-1", "large", str(MAX_CHANNEL_MESSAGE_BYTES + 1)])
def test_invalid_file_limits_fail_on_settings_load(monkeypatch, value):
    monkeypatch.setenv(_LIMIT, value)
    get_settings.cache_clear()
    with pytest.raises(ValidationError, match="channel_file_max_bytes"):
        get_settings()


@pytest.mark.usefixtures("channel")
@pytest.mark.parametrize("source", ["current", "history"])
async def test_presentation_reaches_the_workspace_unchanged(monkeypatch, source):
    monkeypatch.setenv(_LIMIT, "52428800")
    get_settings.cache_clear()
    data = bytes(range(256)) * (38_808_832 // 256)
    assert len(data) == 38_808_832
    slide = ChannelAttachment("deck", title="report.pptx")
    provider = _MediaProvider()
    provider.fetch_attachment = AsyncMock(return_value=FetchedAttachment(data))
    _, ingress, _, tasks = _group_agent(provider, policy="mentions")
    if source == "current":
        await ingress.ingest("wh-1", _authorization("m"))
        await ingress.ingest("wh-1", replace(_observation("m"), attachments=(slide,)))
    else:
        await ingress.ingest("wh-1", replace(_observation("earlier"), attachments=(slide,)))
        await ingress.ingest("wh-1", _message())
    await _run_spawned(tasks)
    provider.fetch_attachment.assert_awaited_once()
    assert provider.fetch_attachment.await_args.kwargs["max_bytes"] == 52_428_800
    sent, = await _inputs()
    path = f"uploads/{sent['input_id']}/report.pptx"
    assert path not in sent["content"] and not sent["content_blocks"]
    fs = _Filesystem()
    writer = _Service(fs, session_id=sent["session_id"])
    item = RuntimeInput(input_id=sent["input_id"], content=sent["content"])
    delivered = await deliver_attachments(
        writer.session, item, repository=InputAttachmentRepository(), write=writer.write_input_attachments,
    )
    words, note = delivered.content_blocks
    assert delivered.content == sent["content"] and words == {"type": "text", "text": sent["content"]}
    assert note["text"].startswith("<attached_files>") and f"- {path} (" in note["text"]
    assert hashlib.sha256(fs.content["/workspace/" + path]).digest() == hashlib.sha256(data).digest()


@pytest.mark.usefixtures("channel")
async def test_adapter_and_core_enforce_the_same_limit_and_continue_after_failure(monkeypatch):
    monkeypatch.setenv(_LIMIT, "9")
    get_settings.cache_clear()
    budgets = {}

    class Sender(_MediaProvider):
        async def fetch_attachment(self, *, binding, attachment, max_bytes):
            budgets[attachment.src] = max_bytes
            if attachment.src == "declared":
                raise APIError(code="INPUT_ATTACHMENT_TOO_LARGE", status_code=413, message="private URL")
            if attachment.src == "interrupted":
                raise OSError("private URL")
            if attachment.src in ("missing-size", "understated"):
                return FetchedAttachment(b"x" * 10)
            if attachment.kind == "image":
                return await super().fetch_attachment(binding=binding, attachment=attachment, max_bytes=max_bytes)
            return FetchedAttachment(b"x" * 9)

    _, ingress, _, tasks = _group_agent(Sender())
    names = ("declared", "missing-size", "understated", "interrupted", "exact")
    files = tuple(ChannelAttachment(name, title=name) for name in names)
    await ingress.ingest("wh-1", _message(attachments=(*files, _IMAGE)))
    await _run_spawned(tasks)
    assert budgets == {**dict.fromkeys(names, 9), "image": 26_214_400}
    sent, = await _inputs()
    for name in names[:3]:
        assert f"{name}: it is larger than 9 bytes" in sent["content"]
    assert "interrupted: it could not be fetched" in sent["content"]
    assert "private URL" not in sent["content"]
    stored = await fetch_all(select(_FILES.name, _FILES.size, _FILES.input_id).order_by(_FILES.ordinal))
    assert [r["name"] for r in stored] == ["exact", _IMAGE.title]
    assert stored[0]["size"] == 9 and all(r["input_id"] == sent["input_id"] for r in stored)


@pytest.mark.usefixtures("channel")
@pytest.mark.parametrize("extra", [0, 1])
async def test_newest_files_get_priority_within_the_shared_budget(monkeypatch, extra):
    monkeypatch.setenv(_LIMIT, "7")
    monkeypatch.setattr(channel_ingress_service, "MAX_CHANNEL_MESSAGE_BYTES", 10)
    get_settings.cache_clear()
    sizes = {"old": 1, "recent": 4 + extra, "current": 6}
    budgets = {}

    class Sender(_MediaProvider):
        async def fetch_attachment(self, *, binding, attachment, max_bytes):
            budgets[attachment.src] = max_bytes
            return FetchedAttachment(bytes(sizes[attachment.src]))

    _, ingress, _, tasks = _group_agent(Sender(), policy="mentions")
    history = tuple(ChannelAttachment(key, title=key) for key in ("old", "recent"))
    await ingress.ingest("wh-1", replace(_observation("previous"), attachments=history))
    await ingress.ingest("wh-1", _message(attachments=(ChannelAttachment("current", title="current"),)))
    await _run_spawned(tasks)
    sent, = await _inputs()
    stored = await fetch_all(select(_FILES.name, _FILES.size).order_by(_FILES.ordinal))
    assert [row["name"] for row in stored] == ["old" if extra else "recent", "current"]
    assert sum(row["size"] for row in stored) == (7 if extra else 10)
    assert budgets["current"] == 7 and budgets["recent"] == 4
    if extra:
        assert budgets["old"] == 4 and "4 bytes left" in sent["content"]
    else:
        assert "old" not in budgets and "10-byte message limit" in sent["content"]


@pytest.mark.usefixtures("channel")
@pytest.mark.parametrize("fault", ["before", "after", "duplicate"])
async def test_failed_acceptance_only_discards_its_unbound_files(monkeypatch, fault):
    _, ingress, _, tasks = _group_agent(_MediaProvider())
    other = await InputAttachmentRepository().stage(
        owner_user_id="creator", scope="channel:wh-1", name="other", media_type="text/plain",
        data=b"unrelated", ttl=STAGED_TTL,
    )
    send = ingress._session_runtime.send_as

    async def interrupted(*args, **kwargs):
        if fault == "duplicate":
            return {"duplicate": True}
        if fault == "after":
            await send(*args, **kwargs)
        raise RuntimeError("simulated interruption")

    monkeypatch.setattr(ingress._session_runtime, "send_as", interrupted)
    await ingress.ingest("wh-1", _message(attachments=(_FILE,)))
    await _run_spawned(tasks)
    rows = await fetch_all(select(_FILES.attachment_id, _FILES.input_id))
    assert [r["attachment_id"] for r in rows if not r["input_id"]] == [other["attachment_id"]]
    assert len([r for r in rows if r["input_id"]]) == int(fault == "after")


@pytest.mark.usefixtures("channel")
async def test_cancelled_drive_discards_a_stage_that_commits_late(monkeypatch):
    started = asyncio.Event()
    finish = asyncio.Event()
    stage_many = InputAttachmentRepository.stage_many

    async def delayed(repo, entries):
        started.set()
        await finish.wait()
        return await stage_many(repo, entries)

    monkeypatch.setattr(InputAttachmentRepository, "stage_many", delayed)
    _, ingress, _, tasks = _group_agent(_MediaProvider())
    await ingress.ingest("wh-1", _message(attachments=(_FILE,)))
    drive = asyncio.create_task(tasks.pop(0))
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
    finally:
        drive.cancel()
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await drive
    assert not await _inputs()
    assert not await fetch_all(select(_FILES.attachment_id))


async def test_files_are_stored_in_pieces_and_kept_only_on_their_way(database, monkeypatch):
    monkeypatch.setattr(input_attachment_repository, "CHUNK_BYTES", 3)
    repo = InputAttachmentRepository()
    common = dict(owner_user_id="u", scope="channel:test", ttl=STAGED_TTL, media_type="application/octet-stream")
    batch = [dict(common, name="small", data=b"abcd"), dict(common, name="large", data=b"0123456789")]
    pieces = []

    def interrupt(_conn, _cursor, statement, parameters, *_):
        if "input_attachment_chunks" in statement and statement.lstrip().upper().startswith("INSERT"):
            pieces.append(parameters)
            if len(pieces) == 4:
                raise RuntimeError("connection interrupted")

    engine = get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError, match="connection interrupted"):
            await repo.stage_many(batch)
    finally:
        event.remove(engine, "before_cursor_execute", interrupt)
    assert not await fetch_all(select(_FILES.attachment_id))
    assert not await fetch_all(select(_CHUNKS.attachment_id))

    small, large = [r["attachment_id"] for r in await repo.stage_many(batch)]
    sizes = [len(r["data"]) for r in await fetch_all(select(_CHUNKS.data))]
    assert sorted(sizes) == [1, 1, 3, 3, 3, 3]
    assert await repo.read_all(large) == b"0123456789"
    await create_agent("agent-1")
    await SessionRepository().create_session(
        {"session_id": "sess-1", "user_id": "u", "session_kind": "agent_chat", "agent_id": "agent-1", "state": "READY"}
    )
    runtime = SessionRuntimeRepository()
    assert await runtime.accept_input(
        session_id="sess-1", input_id="in-1", client_message_id="m-1", content="files", owner_user_id="u",
        author_user_id="u", source="console", attachments=[(small, "file"), (large, "file")], attachment_owner="u",
    )
    await repo.mark_sent_inline([small])
    # A redelivery writes the files again, so an input still on its way keeps them.
    await release_transit_bytes("sess-1", ["in-1"])
    assert await repo.read_all(large) == b"0123456789"

    monkeypatch.setattr(input_attachment_repository, "_RELEASE_CHUNKS", 2)
    deletes = []

    def count(_conn, _cursor, statement, *_):
        if statement.lstrip().upper().startswith("DELETE FROM INPUT_ATTACHMENT_CHUNKS"):
            deletes.append(statement)

    reader = await runtime.claim_reader("sess-1", owner="reader", ttl_s=30)
    assert reader is not None
    event.listen(engine, "before_cursor_execute", count)
    try:
        assert await runtime.record(reader, FactBatch(facts=[InputsAdmitted(("in-1",))]), ttl_s=30)
        await asyncio.gather(*runtime._releases)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(deletes) == 2
    assert await repo.read_all(small) == b"abcd"
    assert not await repo.stored(await repo.bound_file("sess-1", large))
    with pytest.raises(LookupError):
        await repo.read_all(large)


async def _bind(*attachment_ids: str, input_id: str) -> None:
    await create_agent("agent-1")
    await SessionRepository().create_session(
        {"session_id": "sess-1", "user_id": "u", "session_kind": "agent_chat", "agent_id": "agent-1", "state": "READY"}
    )
    for ordinal, attachment_id in enumerate(attachment_ids):
        await execute(update(InputAttachment.__table__).where(_FILES.attachment_id == attachment_id).values(
            session_id="sess-1", input_id=input_id, ordinal=ordinal, kind="file", expires_at=None,
        ))


_PNG = b"\x89PNG\r\n\x1a\n" + bytes(32)
_CAPABILITIES = {
    "input_content_types": ["text", "image", "document"],
    "input_content_limits": {
        "image": {"media_types": ["image/png"], "max_bytes": 1024, "max_count": 2},
        "document": {"media_types": ["application/pdf", "text/plain"], "max_bytes": 1024},
    },
}


async def test_files_the_engine_reads_also_ride_in_the_message(database, monkeypatch):
    monkeypatch.setattr(attachments, "INLINE_MESSAGE_BYTES", 100)
    repo = InputAttachmentRepository()
    common = dict(owner_user_id="u", scope="channel:test", ttl=STAGED_TTL)
    rows = await repo.stage_many([
        dict(common, name="photo.png", media_type="image/png", data=_PNG),
        dict(common, name="notes.txt", media_type="text/plain", data=b"alpha"),
        dict(common, name="deck.pptx", media_type="application/vnd.ms-powerpoint", data=b"pptx"),
        dict(common, name="big.pdf", media_type="application/pdf", data=b"%PDF" + bytes(2000)),
        dict(common, name="late.txt", media_type="text/plain", data=bytes(80)),
    ])
    ids = [row["attachment_id"] for row in rows]
    await _bind(*ids, input_id="in-1")
    fs = _Filesystem()
    writer = _Service(fs, session_id="sess-1")
    session = {**writer.session, "engine_capabilities": _CAPABILITIES}
    item = RuntimeInput(input_id="in-1", content="look")

    delivered = await deliver_attachments(session, item, repository=repo, write=writer.write_input_attachments)

    for name in ("photo.png", "notes.txt", "deck.pptx", "big.pdf", "late.txt"):
        assert f"/workspace/uploads/in-1/{name}" in fs.content
    words, note, image, document = delivered.content_blocks
    assert delivered.content == "look" and words == {"type": "text", "text": "look"}
    assert note["type"] == "text" and note["text"].endswith("</attached_files>")
    assert "\n- uploads/in-1/photo.png (image/png, " in note["text"] and "look" not in note["text"]
    assert image["type"] == "image" and image["source"]["media_type"] == "image/png"
    assert document["type"] == "document" and document["filename"] == "notes.txt"
    inline = {r["name"] for r in await fetch_all(select(_FILES.name).where(_FILES.sent_inline.is_(True)))}
    assert inline == {"photo.png", "notes.txt"}


@pytest.mark.usefixtures("channel")
async def test_larger_channel_limit_does_not_raise_other_upload_limits(monkeypatch):
    assert get_settings().channel_file_max_bytes == MAX_ATTACHMENT_BYTES == 26_214_400
    monkeypatch.setenv(_LIMIT, "52428800")
    get_settings.cache_clear()
    assert get_settings().channel_file_max_bytes == 52_428_800
    assert speech_input_options(load_astrabox_settings())["max_audio_bytes"] == 26_214_400
    service = SatoriService(UserContext("creator"), "agent-1")
    monkeypatch.setattr(service, "login", AsyncMock())
    part = UploadFile(io.BytesIO(bytes(MAX_ATTACHMENT_BYTES + 1)), filename="too-large.txt")
    with pytest.raises(APIError, match="26214400") as error:
        await service.upload([("upload", part)])
    assert error.value.status_code == 413
    assert not await fetch_all(select(_FILES.attachment_id))
