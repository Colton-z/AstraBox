"""A2A pages and references must see exactly the same journaled tasks as GetTask.

Every message of the caller's conversations with the Agent is a task, the
console's included, and every conversation is a context.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import InvalidParamsError, TaskNotFoundError
from sqlalchemy import insert, update

from astrabox.common.utils.user_context import UserContext
from astrabox.core.service.orchestrator import service_registry
from astrabox.persistence.repository.session_repository import SessionRepository
from astrabox.persistence.sql import execute
from astrabox.persistence.sql.models.sessions import (
    Session, SessionInput, SessionOutput, SessionResponse, SessionResponseInput,
)
from tests.unit.agents.start_agent_task_test import _call, _FIRST, _inputs, _setup

pytestmark = pytest.mark.usefixtures("database")
_USER = UserContext("executor", org_id="org")


async def _finish(sent, when, *, reject=False):
    sid = sent["session_id"]
    ids = {"session_id": sid, "response_id": f"reply-{sent['input_id']}"}
    await execute(insert(SessionResponse).values(
        **ids, origin="input", status="ended", outcome="completed",
        started_at=when - timedelta(seconds=1), ended_at=when,
    ))
    await execute(insert(SessionResponseInput).values(**ids, input_id=sent["input_id"]))
    await execute(update(SessionInput).where(SessionInput.input_id == sent["input_id"]).values(
        state="admitted", response_id=ids["response_id"],
    ))
    if reject:
        await execute(insert(SessionOutput).values(**ids, seq=1, part={
            "type": "data-tool-card", "data": {
                "kind": "a2a_task_outcome", "state": "TASK_STATE_REJECTED", "message": "No",
            },
        }))


async def test_filtered_pages_use_last_update_and_the_journal_input_id(monkeypatch):
    mcp, _ = await _setup(monkeypatch)
    service = service_registry.get_agent_a2a_service()
    for n in range(5):
        assert "result" in await _call(mcp, args={**_FIRST, "message_id": f"m{n}"})
    first, second, third, pending, deleted = await _inputs()
    end = datetime.now(timezone.utc) + timedelta(seconds=10)
    await _finish(first, end)
    await _finish(second, end - timedelta(seconds=1), reject=True)
    await _finish(third, end - timedelta(seconds=2))
    await execute(update(Session).where(Session.session_id == deleted["session_id"]).values(deleted=True))
    ids = [i["client_message_id"] for i in [first, second, third, pending]]
    assert ids[0] != first["input_id"]
    results = await service.list(_USER, "target", a2a.ListTasksRequest(include_artifacts=True))
    assert [t.id for t in results.tasks] == ids
    assert results.total_size == 4 and not results.next_page_token
    for task in results.tasks:
        assert task == await service.get(_USER, "target", a2a.GetTaskRequest(id=task.id))
    assert results.tasks[1].status.state == a2a.TASK_STATE_REJECTED
    params = a2a.ListTasksRequest(status=a2a.TASK_STATE_COMPLETED, page_size=1, history_length=0)
    page = await service.list(_USER, "target", params)
    assert page.total_size == 2 and page.next_page_token and page.tasks[0].id == ids[0]
    assert not page.tasks[0].history and not page.tasks[0].artifacts
    params.page_token = page.next_page_token
    page = await service.list(_USER, "target", params)
    assert page.total_size == 2 and not page.next_page_token and page.tasks[0].id == ids[2]
    params = a2a.ListTasksRequest(status_timestamp_after=results.tasks[1].status.timestamp)
    assert (await service.list(_USER, "target", params)).total_size == 2
    params.status_timestamp_after.nanos += 1
    assert (await service.list(_USER, "target", params)).total_size == 1
    params = a2a.ListTasksRequest(status=a2a.TASK_STATE_REJECTED)
    assert (await service.list(_USER, "target", params)).tasks[0].id == ids[1]
    refs = await service._referenced(_USER, [ids[1], ids[0]])
    assert [r["state"] for r in refs] == ["TASK_STATE_REJECTED", "TASK_STATE_COMPLETED"]
    assert not (await service.list(UserContext("executor", org_id="another"), "target", params)).tasks
    for options in [{"page_size": 0}, {"page_size": 101}, {"page_token": "invalid"}, {"status": 987}]:
        with pytest.raises(InvalidParamsError):
            await service.list(_USER, "target", a2a.ListTasksRequest(**options))


async def test_a_console_message_is_a_task_its_conversation_continues_and_cancels(monkeypatch):
    _, runtime = await _setup(monkeypatch)
    service = service_registry.get_agent_a2a_service()
    await SessionRepository().create_session({
        "session_id": "console", "user_id": "executor", "org_id": "org", "agent_id": "target",
        "session_kind": "agent_chat", "state": "READY",
    })
    await runtime.send_as(
        "console", "Summarize the report", author_user_id="executor", source="console", client_message_id="c1",
    )
    sent, = await _inputs()
    page = await service.list(_USER, "target", a2a.ListTasksRequest(context_id="console"))
    task, = page.tasks
    assert (task.id, task.context_id, task.status.state) == (sent["input_id"], "console", a2a.TASK_STATE_SUBMITTED)
    assert task.history[0].message_id == "c1" and task.history[0].parts[0].text == "Summarize the report"
    assert task == await service.get(_USER, "target", a2a.GetTaskRequest(id=sent["input_id"]))
    with pytest.raises(TaskNotFoundError):
        await service.get(UserContext("executor", org_id="another"), "target", a2a.GetTaskRequest(id=task.id))

    follow = await service.send(_USER, "target", a2a.SendMessageRequest(
        message=a2a.Message(
            message_id="f1", context_id=task.context_id, role=a2a.ROLE_USER, parts=[a2a.Part(text="And totals")],
        ),
        configuration=a2a.SendMessageConfiguration(return_immediately=True),
    ))
    assert (follow.context_id, follow.metadata["session_id"]) == ("console", "console")
    page = await service.list(_USER, "target", a2a.ListTasksRequest(context_id="console"))
    assert {t.id for t in page.tasks} == {task.id, follow.id} and page.total_size == 2

    cancel = AsyncMock()
    monkeypatch.setattr(runtime, "cancel_input", cancel)
    await service.cancel(_USER, "target", a2a.CancelTaskRequest(id=task.id))
    assert cancel.await_args.kwargs["allowed"] == {sent["input_id"], follow.metadata["input_id"]}
