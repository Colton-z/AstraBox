"""Upgrading keeps the bytes of files the runtime does not hold yet, and only those."""

from __future__ import annotations

import asyncio

from alembic import command
from sqlalchemy import text

from astrabox.persistence.repository.input_attachment_repository import InputAttachmentRepository
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.sql.engine import dispose_engine
from astrabox.persistence.sql.migrate import alembic_config
from astrabox.persistence.sql.ops import transaction
from tests.unit._agent_ledger import create_agent


async def _migrate(url: str, revision: str) -> None:
    await dispose_engine()
    await asyncio.to_thread(
        command.upgrade if revision == "head" else command.downgrade, alembic_config(url), revision,
    )
    await dispose_engine()


async def test_upgrade_keeps_only_bytes_the_runtime_does_not_hold(database: str) -> None:
    await create_agent("agent-1")
    await SessionRepository().create_session(
        {"session_id": "sess-1", "user_id": "u", "session_kind": "agent_chat", "agent_id": "agent-1", "state": "READY"}
    )
    await _migrate(database, "0036")

    async def stored_before(conn) -> None:
        for input_id, state in (("in-open", "delivered"), ("in-failed", "failed"), ("in-done", "admitted")):
            await conn.execute(text(
                "INSERT INTO session_inputs (session_id, input_id, client_message_id, content, state) "
                "VALUES ('sess-1', :input_id, :input_id, 'files', :state)"
            ), {"input_id": input_id, "state": state})
        for attachment_id, input_id, data in (
            ("staged", None, b"staged bytes"), ("open", "in-open", b"open bytes"),
            ("failed", "in-failed", b"failed bytes"), ("done", "in-done", b"done bytes"),
        ):
            bound = input_id is not None
            expires = "NULL" if bound else "now() + interval '1 hour'"
            await conn.execute(text(
                "INSERT INTO input_attachments (attachment_id, owner_user_id, scope, session_id, input_id, ordinal,"
                " kind, name, media_type, size, data, expires_at)"
                " VALUES (:id, 'u', 'console', :sid, :input_id, :ordinal, :kind, :name, 'text/plain', :size, :data,"
                f" {expires})"
            ), {"id": attachment_id, "name": attachment_id, "sid": "sess-1" if bound else None, "input_id": input_id,
                "ordinal": 0 if bound else None, "kind": "file" if bound else None,
                "size": len(data), "data": data})

    await transaction(stored_before)
    await _migrate(database, "head")

    repo = InputAttachmentRepository()
    assert await repo.read_all("staged") == b"staged bytes"
    assert await repo.read_all("open") == b"open bytes"
    assert await repo.read_all("failed") == b"failed bytes"
    assert not await repo.stored(await repo.bound_file("sess-1", "done"))
    assert not (await repo.bound_file("sess-1", "open"))["sent_inline"]
