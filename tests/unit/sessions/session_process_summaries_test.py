"""Process summary claim fencing and writing-system guardrails."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import update

from astrabox.core.service.orchestrator.session_title_service import (
    ConversationTitleModel,
    SessionTitleGenerationError,
    TitleModelRequestConfig,
)
from astrabox.persistence.repository.process_summary_repository import ProcessSummaryRepository
from astrabox.persistence.sql import execute
from astrabox.persistence.sql.models.sessions import ProcessSummary
from tests.unit._claude_session import create_session


@pytest.mark.usefixtures("database")
async def test_a_late_finish_from_an_expired_claim_never_overwrites_the_retry() -> None:
    # The first writer's lease lapses while its model call is still out; a
    # page retries. The first writer's outcome then lands: without the claim
    # token in the finish condition it would replace the retry's label.
    session_id = await create_session()
    repo = ProcessSummaryRepository()
    first = await repo.claim(session_id, "r1", through_seq=5, response_completed=True)
    assert first is not None
    assert await repo.claim(session_id, "r1", through_seq=5, response_completed=True) is None
    await execute(update(ProcessSummary.__table__).values(expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc)))
    assert (await repo.read(session_id, ["r1"]))["r1"]["status"] == "failed"

    retry = await repo.claim(session_id, "r1", through_seq=6, response_completed=True, retry_failed=True)
    assert retry is not None and retry != first
    assert not await repo.finish(session_id, "r1", claim_token=first, status="completed", summary="OLD", error=None)
    assert await repo.finish(session_id, "r1", claim_token=retry, status="completed", summary="NEW", error=None)

    assert (await repo.read(session_id, ["r1"]))["r1"]["summary"] == "NEW"
    assert await repo.claim(session_id, "r1", through_seq=7, response_completed=True, retry_failed=True) is None


def _stub_title_model(reply_label: str) -> tuple[ConversationTitleModel, AsyncMock]:
    model = ConversationTitleModel.__new__(ConversationTitleModel)
    complete = AsyncMock(return_value=json.dumps({"label": reply_label}, ensure_ascii=False))
    setattr(model, "_complete_json", complete)
    return model, complete


def _req_config() -> TitleModelRequestConfig:
    return TitleModelRequestConfig(base_url="http://gateway.test", api_key="sk-test", model_name="test-model")


async def test_process_summary_enforces_latin_only_for_english_prompt() -> None:
    model, complete = _stub_title_model("Read nginx config and searched logs")
    label = await model.generate_process_summary(
        user_text="Why is the dashboard slow?",
        process_text="read nginx.conf",
        request_config=_req_config(),
    )
    assert label == "Read nginx config and searched logs"
    user_prompt = complete.await_args.kwargs["user_prompt"]
    assert "Latin script" in user_prompt
    assert "Latin letters only" in user_prompt

    bad_model, _ = _stub_title_model("读取 nginx 配置")
    with pytest.raises(SessionTitleGenerationError):
        await bad_model.generate_process_summary(
            user_text="Why is the dashboard slow?",
            process_text="read nginx.conf",
            request_config=_req_config(),
        )


async def test_process_summary_allows_chinese_and_latin_names_for_chinese_prompt() -> None:
    model, complete = _stub_title_model("列出工作区并检查 skill-creator")
    label = await model.generate_process_summary(
        user_text="帮我查一下 /skill-creator 怎么用",
        process_text="ls /workspace",
        request_config=_req_config(),
    )
    assert label == "列出工作区并检查 skill-creator"
    assert "Chinese characters (Han)" in complete.await_args.kwargs["user_prompt"]


async def test_process_summary_bare_slash_command_follows_assistant_language() -> None:
    en_model, en_complete = _stub_title_model("Listed workspace, installed skills, and memory index")
    label = await en_model.generate_process_summary(
        user_text="/skill-creator",
        process_text="ls -la /workspace",
        assistant_text="The workspace is empty and there are no other skills besides skill-creator.",
        request_config=_req_config(),
    )
    assert label == "Listed workspace, installed skills, and memory index"
    assert "Latin letters only" in en_complete.await_args.kwargs["user_prompt"]

    bad_en_model, _ = _stub_title_model("列出工作区、已安装技能和记忆索引")
    with pytest.raises(SessionTitleGenerationError):
        await bad_en_model.generate_process_summary(
            user_text="/skill-creator",
            process_text="ls -la /workspace",
            assistant_text="The workspace is empty and there are no other skills besides skill-creator.",
            request_config=_req_config(),
        )

    zh_model, zh_complete = _stub_title_model("列出工作区、已安装技能和记忆索引")
    zh_label = await zh_model.generate_process_summary(
        user_text="/skill-creator",
        process_text="ls -la /workspace",
        assistant_text="工作区目前是空的，除了 skill-creator 之外没有其他技能。",
        request_config=_req_config(),
    )
    assert zh_label == "列出工作区、已安装技能和记忆索引"
    assert "Chinese characters (Han)" in zh_complete.await_args.kwargs["user_prompt"]


async def test_process_summary_empty_user_text_follows_assistant_language() -> None:
    en_model, en_complete = _stub_title_model("Checked disk usage and rotated logs")
    label = await en_model.generate_process_summary(
        user_text="",
        process_text="df -h",
        assistant_text="Disk usage is healthy at 22%.",
        request_config=_req_config(),
    )
    assert label == "Checked disk usage and rotated logs"
    assert "Latin letters only" in en_complete.await_args.kwargs["user_prompt"]

    bad_model, _ = _stub_title_model("检查磁盘使用情况")
    with pytest.raises(SessionTitleGenerationError):
        await bad_model.generate_process_summary(
            user_text="",
            process_text="df -h",
            assistant_text="Disk usage is healthy at 22%.",
            request_config=_req_config(),
        )
