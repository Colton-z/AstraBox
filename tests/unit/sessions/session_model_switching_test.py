"""Unit tests for default model updates and per-session mid-conversation model switching."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.common.utils.user_context import UserContext
from astrabox.config.settings import AstraBoxSettings
from astrabox.core.model import AgentView, SessionState
from astrabox.core.service.model_accounts.service import CODEX_CLIENT_VERSION
from astrabox.core.service.orchestrator import sandbox_runner
from astrabox.core.service.orchestrator.agent_config_service import _apply_session_model_override
from astrabox.core.service.orchestrator.engine.claude_runtime_client import ClaudeRuntimeClient
from astrabox.core.service.orchestrator.engine.codex_runtime_client import CodexRuntimeClient
from astrabox.core.service.orchestrator.engine.runner_link import (
    REQUIRED_RUNNER_WIRE_CAPABILITIES,
    RunnerLink,
)
from astrabox.core.service.orchestrator.engine.runtime import (
    RuntimeInput,
    RuntimeModelSwitchRestartRequired,
    RuntimeState,
)
from astrabox.core.service.orchestrator.session_lifecycle.service import SessionLifecycleService
from astrabox.core.service.orchestrator.session_runtime.feed import Notice, SessionFeed
from astrabox.core.service.orchestrator.session_runtime.reader import ReaderHooks, SessionReader
from astrabox.persistence.repository.session_runtime_repository import ReaderLease


def test_default_model_and_codex_client_version_updated() -> None:
    assert AstraBoxSettings.model_fields["llm_model"].default == "claude-opus-5-6"
    assert CODEX_CLIENT_VERSION == "0.180.0"
    assert "set_model" in sandbox_runner.RUNNER_WIRE_CAPABILITIES
    assert "set_model" not in REQUIRED_RUNNER_WIRE_CAPABILITIES
    assert set(REQUIRED_RUNNER_WIRE_CAPABILITIES).issubset(sandbox_runner.RUNNER_WIRE_CAPABILITIES)


def test_apply_session_model_override() -> None:
    base = AgentView(
        agent_id="a1",
        name="demo",
        model="claude-sonnet-5-6",
        model_config={"endpoint_provider": "anthropic_api_key", "model_name": "claude-sonnet-5-6"},
    )
    same = _apply_session_model_override(base, {"model_name": "claude-sonnet-5-6"})
    assert same is base

    empty = _apply_session_model_override(base, {"model_name": "  "})
    assert empty is base

    overridden = _apply_session_model_override(base, {"model_name": "claude-opus-5-6"})
    assert overridden.model == "claude-opus-5-6"
    assert overridden.model_config == {
        "endpoint_provider": "anthropic_api_key",
        "model_name": "claude-opus-5-6",
    }


@pytest.mark.asyncio
async def test_codex_set_model_propagates_to_turn_start_and_collaboration_mode() -> None:
    link = MagicMock()
    link.is_live = True
    client = CodexRuntimeClient(
        link=link,
        model="gpt-6.1-sol",
        turn_options={"collaborationMode": {"mode": "default", "settings": {}}},
    )
    client._thread_id = "thr-1"
    await client.set_model("gpt-6.3-astra")
    params = client._turn_start_params(
        RuntimeInput(input_id="in-1", content="hi"),
        [{"type": "text", "text": "hi", "text_elements": []}],
    )
    assert params["model"] == "gpt-6.3-astra"
    assert params["collaborationMode"]["settings"]["model"] == "gpt-6.3-astra"


@pytest.mark.asyncio
async def test_claude_runtime_client_set_model_capability_and_fallback() -> None:
    hello = {"boot_id": "boot-1", "engine_contract": {"wire_capabilities": ["error_process_report"]}}

    link_old = MagicMock()
    link_old.supports_set_model = False
    link_old.set_model = AsyncMock()
    client_old = ClaudeRuntimeClient(
        link_old, session_id="s1", hello=hello, resume_session_key=None
    )
    with pytest.raises(RuntimeModelSwitchRestartRequired):
        await client_old.set_model("claude-opus-5-6")
    link_old.set_model.assert_not_awaited()

    link_new = MagicMock()
    link_new.supports_set_model = True
    link_new.set_model = AsyncMock()
    client_new = ClaudeRuntimeClient(
        link_new, session_id="s1", hello=hello, resume_session_key=None
    )
    await client_new.set_model("claude-opus-5-6")
    link_new.set_model.assert_awaited_once_with("claude-opus-5-6")


def test_runner_link_supports_set_model_inspects_hello() -> None:
    link = RunnerLink.__new__(RunnerLink)
    loop = asyncio.new_event_loop()
    try:
        fut_old: asyncio.Future[dict[str, Any]] = loop.create_future()
        fut_old.set_result({"engine_contract": {"wire_capabilities": ["error_process_report"]}})
        link._hello = fut_old
        assert link.supports_set_model is False

        fut_new: asyncio.Future[dict[str, Any]] = loop.create_future()
        fut_new.set_result({"engine_contract": {"wire_capabilities": ["error_process_report", "set_model"]}})
        link._hello = fut_new
        assert link.supports_set_model is True
    finally:
        loop.close()


def _make_lifecycle_service(
    session: dict[str, Any],
    *,
    profile: dict[str, Any] | None = None,
    gateway_models: list[str] | None = None,
    agent_doc: dict[str, Any] | None = None,
    set_model_ok: bool = True,
) -> tuple[SessionLifecycleService, AsyncMock, MagicMock]:
    sessions_repo = MagicMock()
    sessions_repo.set_model_name = AsyncMock(return_value=set_model_ok)
    session_service = MagicMock()
    session_service.must_get_owned_session = AsyncMock(return_value=session)
    agent_repo = MagicMock()
    agent_repo.get_agent = AsyncMock(return_value=agent_doc or {"agent_id": "a1", "model": "claude-sonnet-5-6"})
    agent_config = MagicMock()
    agent_config._agent_repo = agent_repo
    agent_config.resolve_session_harness = AsyncMock(
        return_value=AgentView(
            agent_id="a1",
            name="demo",
            model=str(session.get("model_name") or "claude-sonnet-5-6"),
            runtime_profile_name="rp-1",
            model_account_id="acc-1",
            model_account_owner_id="user-1",
        )
    )
    agent_config.get_runtime_profile = AsyncMock(return_value=profile or {"endpoint_provider": "litellm"})
    agent_config.list_runtime_profile_models = AsyncMock(return_value=gateway_models or ["claude-opus-5-6", "claude-sonnet-5-6"])
    on_session_changed = MagicMock()
    svc = SessionLifecycleService(
        sessions_repo=sessions_repo,
        session_service=session_service,
        agent_config=agent_config,
        runtime_manager=MagicMock(),
        runtime_subjects=MagicMock(),
        assistant_workspace_service=MagicMock(),
        spawn_background_task=MagicMock(),
        on_session_changed=on_session_changed,
    )
    return svc, sessions_repo, on_session_changed


@pytest.mark.asyncio
async def test_list_and_update_session_models_gateway_and_guards() -> None:
    user = UserContext(user_id="user-1", org_id="org-1")
    session = {
        "session_id": "s-1",
        "user_id": "user-1",
        "session_kind": "agent_chat",
        "state": SessionState.READY.value,
        "runtime_status": "idle",
        "agent_id": "a1",
        "agent_state": "ACTIVE",
        "model_name": "custom-model-1",
    }
    svc, repo, changed = _make_lifecycle_service(
        session,
        profile={"endpoint_provider": "litellm"},
        gateway_models=["claude-opus-5-6", "claude-sonnet-5-6"],
        agent_doc={"agent_id": "a1", "model": "claude-sonnet-5-6"},
    )
    listed = await svc.list_session_models(user, "s-1")
    assert listed["can_switch"] is True
    assert listed["allow_custom"] is True
    assert listed["current_model"] == "custom-model-1"
    assert listed["default_model"] == "claude-sonnet-5-6"
    assert listed["models"][0]["id"] == "custom-model-1"

    # No-op when same model.
    noop = await svc.update_session_model(user, "s-1", "custom-model-1")
    assert noop["changed"] is False
    repo.set_model_name.assert_not_awaited()

    # Valid switch.
    updated = await svc.update_session_model(user, "s-1", "claude-opus-5-6")
    assert updated == {
        "session_id": "s-1",
        "model_name": "claude-opus-5-6",
        "previous_model_name": "custom-model-1",
        "changed": True,
    }
    repo.set_model_name.assert_awaited_once_with("s-1", "claude-opus-5-6")
    changed.assert_called_once_with("s-1")

    # Invalid model IDs.
    with pytest.raises(APIError) as exc_bad:
        await svc.update_session_model(user, "s-1", "bad model id")
    assert exc_bad.value.status_code == 400

    # Working session refused.
    session["runtime_status"] = "working"
    with pytest.raises(APIError) as exc_busy:
        await svc.update_session_model(user, "s-1", "claude-sonnet-5-6")
    assert exc_busy.value.status_code == 409
    assert exc_busy.value.code == "SESSION_BUSY"

    # Terminated session refused.
    session["runtime_status"] = "idle"
    session["state"] = SessionState.TERMINATED.value
    with pytest.raises(APIError) as exc_term:
        await svc.update_session_model(user, "s-1", "claude-sonnet-5-6")
    assert exc_term.value.status_code == 409


@pytest.mark.asyncio
async def test_list_session_models_account_error_degrades_gracefully(monkeypatch: pytest.MonkeyPatch) -> None:
    user = UserContext(user_id="user-1", org_id="org-1")
    session = {
        "session_id": "s-2",
        "user_id": "user-1",
        "session_kind": "agent_chat",
        "state": SessionState.READY.value,
        "agent_id": "a1",
        "agent_state": "ACTIVE",
        "model_name": "gpt-6.1-sol",
    }
    svc, _, _ = _make_lifecycle_service(
        session,
        profile={"endpoint_provider": "chatgpt_plan"},
        agent_doc={"agent_id": "a1", "model": "gpt-6.3-astra"},
    )
    fake_account_svc = MagicMock()
    fake_account_svc.list_models = AsyncMock(
        side_effect=APIError(code="MODEL_ACCOUNT_REQUIRED", message="link account", status_code=409)
    )
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.service.get_model_account_service",
        lambda: fake_account_svc,
    )
    listed = await svc.list_session_models(user, "s-2")
    assert listed["allow_custom"] is False
    assert listed["models_error"] == "link account"
    assert listed["models"] == [{"id": "gpt-6.1-sol", "display_name": "gpt-6.1-sol"}]


@pytest.mark.asyncio
async def test_list_session_models_claude_login_uses_curated_models() -> None:
    user = UserContext(user_id="user-1", org_id="org-1")
    session = {
        "session_id": "s-3",
        "user_id": "user-1",
        "session_kind": "agent_chat",
        "state": SessionState.READY.value,
        "agent_id": "a1",
        "agent_state": "ACTIVE",
        "model_name": "claude-sonnet-5-6",
    }
    svc, _, _ = _make_lifecycle_service(session, profile={"endpoint_provider": "claude_login"})
    listed = await svc.list_session_models(user, "s-3")
    ids = [m["id"] for m in listed["models"]]
    assert listed["allow_custom"] is True
    assert "claude-opus-5-6" in ids
    assert "claude-sonnet-5-6" in ids
    assert "claude-haiku-5-5" in ids


@pytest.mark.asyncio
async def test_session_reader_model_notice_and_restart_exit() -> None:
    class _FakeClient:
        engine_kind = "claude_code"
        is_live = True
        engine_session_key = "esk-1"

        def __init__(self) -> None:
            self.closed = asyncio.Event()

        async def submit(self, item: Any) -> None:
            _ = item

        async def events(self, *, after: Any):
            _ = after
            await self.closed.wait()
            if False:  # pragma: no cover
                yield None

        async def state(self) -> RuntimeState:
            return RuntimeState(status="idle")

        async def answer(self, interaction_id: str, response: dict[str, Any]) -> None:
            _ = (interaction_id, response)

        async def interrupt(self, *, cancel_queued: bool = False) -> None:
            _ = cancel_queued

        async def committed(self, cursor: Any) -> None:
            _ = cursor

        async def capabilities(self) -> Any:
            return None

        async def close(self) -> None:
            self.closed.set()

    repo = MagicMock()
    repo.resume_point = AsyncMock(return_value=(0, None))
    repo.expire_controls = AsyncMock()
    repo.pending_controls = AsyncMock(return_value=[])
    repo.undelivered_inputs = AsyncMock(return_value=[])
    repo.pending_answers = AsyncMock(return_value=[])
    repo.renew_reader = AsyncMock(return_value=True)
    repo.record = AsyncMock(return_value=True)

    calls = 0

    async def model_hook() -> None:
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise RuntimeModelSwitchRestartRequired("restart")

    async def same(item: Any) -> Any:
        return item

    async def noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    feed = SessionFeed()
    client = _FakeClient()
    reader = SessionReader(
        lease=ReaderLease("s-model", "owner-1", 1),
        client=client,  # type: ignore[arg-type]
        sandbox_id="sbx-1",
        repo=repo,
        feed=feed,
        hooks=ReaderHooks(
            prepare=same,
            committed=noop,
            status=noop,
            permission_mode=noop,
            model=model_hook,
        ),
    )

    async def poke_model() -> None:
        await asyncio.sleep(0.05)
        for sub in tuple(feed._subscribers.get("s-model", ())):
            sub._put(Notice(kind="model", seq=0))

    task = asyncio.create_task(poke_model())
    exit_reason = await asyncio.wait_for(reader.run(), timeout=2.0)
    await task
    assert exit_reason == "model_restart_required"
    assert calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint_provider",
    ["chatgpt_plan", "anthropic_api_key", "claude_login", "litellm", "user_byok"],
)
async def test_list_session_models_merges_byok_across_all_providers_with_gateway(
    monkeypatch: pytest.MonkeyPatch, endpoint_provider: str
) -> None:
    user = UserContext(user_id="user-1", org_id="org-1")
    session = {
        "session_id": f"s-{endpoint_provider}",
        "user_id": "user-1",
        "session_kind": "agent_chat",
        "state": SessionState.READY.value,
        "agent_id": "a1",
        "agent_state": "ACTIVE",
        "engine_kind": "codex",
        "model_name": "gpt-6.2-sol",
    }
    svc, _, _ = _make_lifecycle_service(
        session,
        profile={"endpoint_provider": endpoint_provider},
        gateway_models=["claude-opus-5-6"],
        agent_doc={"agent_id": "a1", "model": "gpt-6.3-astra"},
    )
    monkeypatch.setenv("ASTRABOX_LITELLM_SERVER_BASE_URL", "http://litellm.internal:4000")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-master-test")

    byok_rows = [
        {
            "id": "byok/mact_ds_1/deepseek-flash",
            "display_name": "deepseek-flash (ds · DeepSeek)",
        },
        {
            "id": "byok/mact_ds_1/deepseek-v4-pro",
            "display_name": "deepseek-v4-pro (ds · DeepSeek)",
        },
    ]
    fake_account_svc = MagicMock()
    fake_account_svc.list_models = AsyncMock(
        return_value=[{"id": "gpt-6.2-sol", "display_name": "GPT-6.2-Sol"}]
    )
    fake_account_svc.list_byok_session_models = AsyncMock(return_value=byok_rows)
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.service.get_model_account_service",
        lambda: fake_account_svc,
    )

    listed = await svc.list_session_models(user, session["session_id"])
    by_id = {m["id"]: m["display_name"] for m in listed["models"]}
    assert by_id["byok/mact_ds_1/deepseek-flash"] == "deepseek-flash (ds · DeepSeek)"
    assert by_id["byok/mact_ds_1/deepseek-v4-pro"] == "deepseek-v4-pro (ds · DeepSeek)"
    if endpoint_provider == "user_byok":
        fake_account_svc.list_byok_session_models.assert_awaited_once_with(
            user, account_id=None, use_gateway_alias=True, engine_kind=None
        )
    else:
        fake_account_svc.list_byok_session_models.assert_awaited_once_with(
            user, use_gateway_alias=True, engine_kind=None
        )


@pytest.mark.asyncio
async def test_list_session_models_without_gateway_filters_direct_byok_by_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.model_accounts.byok import byok_account_compatible_with_engine
    from astrabox.core.service.model_accounts.service import ModelAccountService

    monkeypatch.delenv("ASTRABOX_LITELLM_SERVER_BASE_URL", raising=False)
    monkeypatch.delenv("LITELLM_MASTER_KEY", raising=False)

    ds_account = {
        "account_id": "mact_ds",
        "vendor": "byok_api_key",
        "status": "active",
        "provider_type": "deepseek",
        "label": "ds",
        "base_url": "https://api.deepseek.com/v1",
        "model_ids_json": '["deepseek-flash","deepseek-v4-pro"]',
        "gateway_meta_json": None,
    }
    ds_anth_account = {
        "account_id": "mact_ds_anth",
        "vendor": "byok_api_key",
        "status": "active",
        "provider_type": "deepseek",
        "label": "ds-anth",
        "base_url": "https://api.deepseek.com/anthropic",
        "model_ids_json": '["deepseek-chat"]',
        "gateway_meta_json": None,
    }
    oai_account = {
        "account_id": "mact_oai",
        "vendor": "byok_api_key",
        "status": "active",
        "provider_type": "openai",
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model_ids_json": '["gpt-5"]',
        "gateway_meta_json": None,
    }

    assert byok_account_compatible_with_engine(oai_account, "codex") is True
    assert byok_account_compatible_with_engine(ds_account, "codex") is False
    assert byok_account_compatible_with_engine(ds_anth_account, "claude_code") is True
    assert byok_account_compatible_with_engine(ds_account, "claude_code") is False
    assert byok_account_compatible_with_engine(ds_account, "pi") is True
    assert byok_account_compatible_with_engine(ds_account, "assistant") is True
    assert byok_account_compatible_with_engine(ds_anth_account, "pi") is False

    repo = MagicMock()
    repo.list_accounts = AsyncMock(return_value=[ds_account, ds_anth_account, oai_account])
    svc = ModelAccountService(repository=repo)
    user = UserContext(user_id="user-1", org_id="org-1")

    codex_models = await svc.list_byok_session_models(
        user, use_gateway_alias=False, engine_kind="codex"
    )
    assert codex_models == [{"id": "gpt-5", "display_name": "gpt-5 (OpenAI)"}]

    claude_models = await svc.list_byok_session_models(
        user, use_gateway_alias=False, engine_kind="claude_code"
    )
    assert claude_models == [{"id": "deepseek-chat", "display_name": "deepseek-chat (ds-anth · DeepSeek)"}]

    pi_models = await svc.list_byok_session_models(
        user, use_gateway_alias=False, engine_kind="pi"
    )
    assert [m["display_name"] for m in pi_models] == [
        "deepseek-flash (ds · DeepSeek)",
        "deepseek-v4-pro (ds · DeepSeek)",
        "gpt-5 (OpenAI)",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("engine_kind", "gw_base", "expected_base"),
    [
        ("codex", "http://litellm.astrabox-control.svc.cluster.local", "http://litellm.astrabox-control.svc.cluster.local/v1"),
        ("codex", "http://litellm.astrabox-control.svc.cluster.local/v1", "http://litellm.astrabox-control.svc.cluster.local/v1"),
        ("claude_code", "http://litellm.astrabox-control.svc.cluster.local/v1", "http://litellm.astrabox-control.svc.cluster.local"),
        ("claude_code", "http://litellm.astrabox-control.svc.cluster.local", "http://litellm.astrabox-control.svc.cluster.local"),
        ("pi", "http://litellm.astrabox-control.svc.cluster.local", "http://litellm.astrabox-control.svc.cluster.local/v1"),
        ("assistant", "http://litellm.astrabox-control.svc.cluster.local", "http://litellm.astrabox-control.svc.cluster.local/v1"),
    ],
)
async def test_session_model_access_dynamic_byok_override_per_engine(
    monkeypatch: pytest.MonkeyPatch,
    engine_kind: str,
    gw_base: str,
    expected_base: str,
) -> None:
    from astrabox.core.service.model_accounts.service import ModelAccountToken
    from astrabox.core.service.orchestrator.engine import codex as codex_module
    from astrabox.core.service.orchestrator.engine import provisioning as provisioning_module
    from astrabox.providers import register_builtin_providers
    from astrabox.seams.model import ResolvedModelAccess

    register_builtin_providers()
    target_ref = "byok/mact_ds_42/deepseek-flash"
    fake_account_svc = MagicMock()
    fake_account_svc.conversation_token = AsyncMock(
        return_value=ModelAccountToken(
            account_id="mact_ds_42",
            access_token="sk-vkey-test",
            expires_at=None,
            base_url=gw_base,
            model_name=target_ref,
        )
    )
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.service.get_model_account_service",
        lambda: fake_account_svc,
    )

    # Agent template still carries ChatGPT plan + unrelated account id.
    template = AgentView(
        agent_id="a-codex",
        name="Codex Cloud Assistant",
        engine_kind=engine_kind,
        model="gpt-6.3-astra",
        model_account_id="mact_chatgpt_old",
        model_account_owner_id="user-1",
        model_config={"endpoint_provider": "chatgpt_plan", "model_name": "gpt-6.3-astra"},
    )
    platform = MagicMock()
    platform.resolve_model_access.return_value = ResolvedModelAccess(
        configuration={},
        base_url="https://api.openai.com/v1",
        model_name="gpt-6.3-astra",
        credential=None,
        credential_kind="bearer",
        endpoint_provider="chatgpt_plan",
    )

    resolved = await provisioning_module.session_model_access(
        platform,
        template,
        session_id="s-cross-1",
        user_id="user-1",
        keep_account=True,
        session={"model_name": target_ref},
    )
    assert resolved.endpoint_provider == "user_byok"
    assert resolved.base_url == expected_base
    assert resolved.model_name == target_ref
    assert resolved.credential == "sk-vkey-test"
    assert dict(resolved.extra_headers) == {}
    fake_account_svc.conversation_token.assert_awaited_once_with(
        user_id="user-1",
        vendor="byok_api_key",
        account_id="mact_ds_42",
        session_id="s-cross-1",
        keep=True,
        model_name=target_ref,
    )
    if engine_kind == "codex":
        cfg = codex_module.provider_config(
            resolved.base_url or "",
            endpoint_provider=resolved.endpoint_provider,
            http_headers=dict(resolved.extra_headers) or None,
        )
        provider_entry = cfg["model_providers"][codex_module.CODEX_PROVIDER_ID]
        assert provider_entry["wire_api"] == "responses"
        assert provider_entry["base_url"] == expected_base
        assert provider_entry["name"] != "ChatGPT plan"


@pytest.mark.asyncio
async def test_reader_model_hook_live_same_endpoint_and_restart_cross_endpoint() -> None:
    from astrabox.core.service.orchestrator.session_runtime.host import ConnectedRuntime, RuntimeGone
    from astrabox.core.service.orchestrator.session_runtime.platform import (
        PlatformRuntimeConnector,
        reader_hooks,
    )

    # 1. Same endpoint live switch -> set_model without restart.
    db_session = {"session_id": "s-sw", "model_name": "byok/mact_1/deepseek-flash"}
    sessions = MagicMock()
    sessions.get_session = AsyncMock(side_effect=lambda _sid: dict(db_session))
    sessions.update_session = AsyncMock(return_value=True)
    client = MagicMock()
    client.set_model = AsyncMock()
    connected = ConnectedRuntime(
        client=client,
        sandbox_id="sbx-1",
        sandbox_handle=None,
        runtime_identity={},
        engine_kind="codex",
        refresh=None,
        observe=None,
        session=dict(db_session),
    )
    build_hooks = reader_hooks(
        sessions=sessions,
        runtime_manager=MagicMock(),
        realign_live_sandbox_owners=AsyncMock(),
        committed=AsyncMock(),
        deliver_attachments=AsyncMock(side_effect=lambda _s, i: i),
    )
    hooks = build_hooks("s-sw", connected)
    assert hooks.model is not None

    db_session["model_name"] = "byok/mact_1/deepseek-v4-pro"
    await hooks.model()
    client.set_model.assert_awaited_once_with("byok/mact_1/deepseek-v4-pro")
    sessions.update_session.assert_not_awaited()

    # 2. Cross-account BYOK switch -> marks unavailable + raises restart.
    db_session["model_name"] = "byok/mact_2/gpt-5"
    with pytest.raises(RuntimeModelSwitchRestartRequired):
        await hooks.model()
    sessions.update_session.assert_awaited_once_with(
        "s-sw",
        {"runtime_unavailable": True, "recovery_reason": "model_changed"},
        touch_updated_at=False,
    )

    # 3. Cross-provider switch back to ChatGPT plan -> marks unavailable + raises restart.
    sessions.update_session.reset_mock()
    db_session["model_name"] = "gpt-6.2-sol"
    with pytest.raises(RuntimeModelSwitchRestartRequired):
        await hooks.model()
    sessions.update_session.assert_awaited_once()

    # 4. PlatformRuntimeConnector refuses attaching to a stale box marked model_changed.
    stale_sessions = MagicMock()
    stale_sessions.get_session = AsyncMock(
        return_value={
            "session_id": "s-sw",
            "state": SessionState.READY.value,
            "sandbox_id": "sbx-1",
            "recovery_reason": "model_changed",
        }
    )
    connector = PlatformRuntimeConnector(
        sessions=stale_sessions,
        facts=MagicMock(),
        runtime_ensure=MagicMock(),
        runtime_manager=MagicMock(),
        replace=AsyncMock(),
    )
    with pytest.raises(RuntimeGone) as gone:
        await connector._attachable("s-sw")
    assert gone.value.reason == "model_changed"


@pytest.mark.asyncio
async def test_list_session_models_isolates_user_byok_from_gateway_and_other_users(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    import httpx

    from astrabox.core.service.model_accounts.service import ModelAccountService
    from astrabox.providers.model import LiteLLMModelEndpointProvider

    monkeypatch.setenv("ASTRABOX_LITELLM_SERVER_BASE_URL", "http://litellm.internal:4000")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-master-test")
    monkeypatch.setenv(
        "ASTRABOX_CLOUD_MODELS_CATALOG_JSON",
        json.dumps([{"id": "glm-5.4"}, {"id": "deepseek-v4.1-flash"}]),
    )
    monkeypatch.setenv("ASTRABOX_CLOUD_MODELS_DEFAULT_ID", "glm-5.4")

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        assert url.endswith("/model/info")
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "model_name": "deepseek-v4.1-flash",
                        "model_info": {"db_model": False},
                        "litellm_params": {"api_key": None},
                    },
                    {
                        "model_name": "glm-5.4",
                        "model_info": {"db_model": False},
                        "litellm_params": {"api_key": None},
                    },
                    {
                        "model_name": "byok/mact_user2/secret-model",
                        "model_info": {"db_model": True},
                        "litellm_params": {"api_key": None},
                    },
                    {
                        "model_name": "byok/mact_user1/own-model",
                        "model_info": {"db_model": True},
                        "litellm_params": {"api_key": None},
                    },
                ]
            },
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    accounts_by_user = {
        "user-1": [
            {
                "account_id": "mact_user1",
                "vendor": "byok_api_key",
                "status": "active",
                "provider_type": "deepseek",
                "label": "mine",
                "base_url": "https://api.deepseek.com/v1",
                "model_ids_json": '["own-model"]',
                "gateway_meta_json": None,
            }
        ],
        "user-2": [
            {
                "account_id": "mact_user2",
                "vendor": "byok_api_key",
                "status": "active",
                "provider_type": "openai",
                "label": "theirs",
                "base_url": "https://api.openai.com/v1",
                "model_ids_json": '["secret-model"]',
                "gateway_meta_json": None,
            }
        ],
    }

    repo = MagicMock()
    repo.list_accounts = AsyncMock(side_effect=lambda uid: list(accounts_by_user.get(uid, [])))
    account_svc = ModelAccountService(repository=repo)
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.service.get_model_account_service",
        lambda: account_svc,
    )

    gateway_ids = LiteLLMModelEndpointProvider().list_models()
    assert gateway_ids == ["glm-5.4", "deepseek-v4.1-flash"]

    user1 = UserContext(user_id="user-1", org_id="org-1")
    session = {
        "session_id": "s-iso",
        "user_id": "user-1",
        "session_kind": "agent_chat",
        "state": SessionState.READY.value,
        "agent_id": "a1",
        "agent_state": "ACTIVE",
        "engine_kind": "claude_code",
        "model_name": "glm-5.4",
    }
    svc, _, _ = _make_lifecycle_service(
        session,
        profile={"endpoint_provider": "litellm"},
        gateway_models=gateway_ids,
        agent_doc={"agent_id": "a1", "model": "glm-5.4"},
    )

    listed = await svc.list_session_models(user1, "s-iso")
    ids = [item["id"] for item in listed["models"]]
    assert ids == [
        "glm-5.4",
        "deepseek-v4.1-flash",
        "byok/mact_user1/own-model",
    ]
    assert all("mact_user2" not in mid for mid in ids)


def test_wave34_chatgpt_model_ref_and_endpoint_key() -> None:
    from astrabox.core.service.model_accounts.byok import (
        chatgpt_model_ref,
        model_endpoint_key,
        parse_chatgpt_model_ref,
    )

    ref = chatgpt_model_ref("mact_cgpt_1", "gpt-5.3-codex")
    assert ref == "chatgpt/mact_cgpt_1/gpt-5.3-codex"
    assert parse_chatgpt_model_ref(ref) == ("mact_cgpt_1", "gpt-5.3-codex")
    assert parse_chatgpt_model_ref("glm-5.4") is None
    assert parse_chatgpt_model_ref("byok/mact_1/deepseek-flash") is None
    assert model_endpoint_key(ref) == ("chatgpt_plan", "mact_cgpt_1")
    assert model_endpoint_key("byok/mact_1/deepseek-flash") == ("user_byok", "mact_1")
    assert model_endpoint_key("glm-5.4") == ("default", None)


@pytest.mark.asyncio
async def test_wave34_session_model_access_routes_chatgpt_and_falls_back_to_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator.engine import provisioning as provisioning_module
    from astrabox.seams.model import ResolvedModelAccess

    captured: dict[str, Any] = {}

    class _FakeChatGPTProvider:
        name = "chatgpt_plan"
        credential_owner = "session_owner"

        async def resolve_session_access(
            self, access: ResolvedModelAccess, *, context: Any
        ) -> ResolvedModelAccess:
            captured["chatgpt_model"] = access.model_name
            captured["chatgpt_account"] = context.account_id
            if context.account_id == "missing":
                raise APIError(
                    code="MODEL_ACCOUNT_REQUIRED",
                    message="no ChatGPT account",
                    status_code=409,
                )
            return ResolvedModelAccess(
                configuration=access.configuration,
                base_url="https://chatgpt.com/backend-api/codex",
                model_name=access.model_name,
                credential="tok-chatgpt",
                credential_kind="bearer",
                endpoint_provider="chatgpt_plan",
            )

    class _FakeGatewayProvider:
        name = "litellm"
        credential_owner = "deployment"

    providers = {
        "chatgpt_plan": _FakeChatGPTProvider(),
        "litellm": _FakeGatewayProvider(),
    }

    monkeypatch.setattr(
        "astrabox.seams.model.model_endpoint_for_name",
        lambda name: providers[name],
    )
    monkeypatch.setattr(
        "astrabox.seams.model.default_model_endpoint_name",
        lambda: "litellm",
    )

    async def _identity_describe(access: ResolvedModelAccess) -> ResolvedModelAccess:
        return access

    monkeypatch.setattr(
        "astrabox.seams.model.describe_model_access",
        _identity_describe,
    )

    fake_acct_svc = MagicMock()
    fake_acct_svc.release_session_account = AsyncMock()
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.service.get_model_account_service",
        lambda: fake_acct_svc,
    )

    class _FakePlatform:
        def resolve_model_access(self, cfg: dict[str, Any]) -> ResolvedModelAccess:
            ep = cfg.get("endpoint_provider") or "litellm"
            return ResolvedModelAccess(
                configuration=dict(cfg),
                base_url="http://litellm.internal:4000/v1" if ep == "litellm" else None,
                model_name=cfg.get("model_name") or "glm-5.4",
                credential="sk-gateway" if ep == "litellm" else None,
                credential_kind="bearer",
                endpoint_provider=ep,
            )

    # 1. Explicit chatgpt/<acc>/<slug> dynamically routes to chatgpt_plan with stripped model name
    tpl_gateway = AgentView(
        agent_id="a1",
        name="codex",
        engine_kind="codex",
        model="glm-5.4",
        model_config={"endpoint_provider": "litellm", "model_name": "glm-5.4"},
    )
    resolved_cgpt = await provisioning_module.session_model_access(
        _FakePlatform(),
        tpl_gateway,
        session_id="s-1",
        user_id="u-1",
        session={"model_name": "chatgpt/mact_cgpt_1/gpt-5.3-codex"},
    )
    assert resolved_cgpt.endpoint_provider == "chatgpt_plan"
    assert resolved_cgpt.model_name == "gpt-5.3-codex"
    assert captured["chatgpt_account"] == "mact_cgpt_1"

    # 2. Legacy chatgpt_plan profile with no account gracefully falls back to litellm gateway
    tpl_legacy = AgentView(
        agent_id="a2",
        name="legacy-codex",
        engine_kind="codex",
        model="glm-5.4",
        model_account_id="missing",
        model_account_owner_id="u-1",
        model_config={"endpoint_provider": "chatgpt_plan", "model_name": "glm-5.4"},
    )
    resolved_fallback = await provisioning_module.session_model_access(
        _FakePlatform(),
        tpl_legacy,
        session_id="s-2",
        user_id="u-1",
    )
    assert resolved_fallback.endpoint_provider == "litellm"
    assert resolved_fallback.model_name == "glm-5.4"
    assert resolved_fallback.credential == "sk-gateway"
    fake_acct_svc.release_session_account.assert_awaited_once_with("s-2")


@pytest.mark.asyncio
async def test_wave34_preflight_fallback_order_and_codex_model_choices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator.agent_config_service import AgentConfigService

    user = UserContext(user_id="u-codex", org_id="org-1")

    # Stub settings default model
    class _FakeSettings:
        model_endpoint_provider = "litellm"
        model_name = "glm-5.4"
        llm_model = "glm-5.4"

    monkeypatch.setattr(
        "astrabox.common.utils.settings.load_astrabox_settings",
        lambda: _FakeSettings(),
    )
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.byok.litellm_byok_server_config",
        lambda: ("http://litellm.internal:4000", "sk-master"),
    )
    monkeypatch.setattr(
        "astrabox.seams.model.default_model_endpoint_name",
        lambda: "litellm",
    )

    gw_models_state: dict[str, list[str]] = {"models": ["glm-5.4", "deepseek-v4.1-flash"]}

    class _FakeGw:
        def list_models(self, *, settings: Any = None) -> list[str]:
            return list(gw_models_state["models"])

    monkeypatch.setattr(
        "astrabox.seams.model.model_endpoint_for_name",
        lambda _name: _FakeGw(),
    )

    byok_state: dict[str, list[dict[str, str]]] = {
        "models": [{"id": "byok/mact_ds/deepseek-flash", "display_name": "deepseek-flash (ds · DeepSeek)"}]
    }
    chatgpt_state: dict[str, list[dict[str, str]]] = {
        "models": [{"id": "chatgpt/mact_cgpt/gpt-5.3-codex", "display_name": "GPT-5.3 Codex (me · ChatGPT)"}]
    }

    fake_acct_svc = MagicMock()
    fake_acct_svc.list_accounts = AsyncMock(return_value=[])
    fake_acct_svc.list_byok_session_models = AsyncMock(
        side_effect=lambda *_a, **_kw: list(byok_state["models"])
    )
    fake_acct_svc.list_chatgpt_session_models = AsyncMock(
        side_effect=lambda *_a, **_kw: list(chatgpt_state["models"])
    )
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.service.get_model_account_service",
        lambda: fake_acct_svc,
    )

    tpl = AgentView(
        agent_id="a-codex",
        name="Codex Cloud Assistant",
        runtime_profile_name="codex-chatgpt-plan",
        engine_kind="codex",
        model="gpt-6.3-astra",
    )
    svc, _, _ = _make_lifecycle_service(
        {"session_id": "s-c", "user_id": "u-codex", "session_kind": "agent_chat", "state": SessionState.READY.value, "agent_id": "a-codex", "agent_state": "ACTIVE", "engine_kind": "codex"},
        profile={"endpoint_provider": "chatgpt_plan", "engine_kind": "codex"},
        gateway_models=gw_models_state["models"],
    )

    # 1. No ChatGPT account + BYOK present -> prefers BYOK (no 409)
    assert await svc._preflight_resolve_agent_session_model(user, tpl, None) == "byok/mact_ds/deepseek-flash"

    # 2. No ChatGPT account + no BYOK + vendor account models available -> uses vendor ref (no 409)
    byok_state["models"] = []
    assert await svc._preflight_resolve_agent_session_model(user, tpl, None) == "chatgpt/mact_cgpt/gpt-5.3-codex"

    # 3. No ChatGPT + no BYOK + hosted gateway present -> falls back to default hosted model (no 409)
    saved_cgpt = chatgpt_state["models"]
    chatgpt_state["models"] = []
    assert await svc._preflight_resolve_agent_session_model(user, tpl, None) == "glm-5.4"

    # 4. Truly zero accounts AND zero hosted models -> raises MODEL_ACCOUNT_REQUIRED
    gw_models_state["models"] = []
    with pytest.raises(APIError) as exc_info:
        await svc._preflight_resolve_agent_session_model(user, tpl, None)
    assert exc_info.value.code == "MODEL_ACCOUNT_REQUIRED"
    chatgpt_state["models"] = saved_cgpt

    # 4. Gateway Codex profile choices include hosted + BYOK + ChatGPT Plan
    byok_state["models"] = [{"id": "byok/mact_ds/deepseek-flash", "display_name": "deepseek-flash (ds · DeepSeek)"}]
    cfg_svc = AgentConfigService.__new__(AgentConfigService)
    cfg_svc.get_runtime_profile = AsyncMock(
        return_value={"name": "codex", "enabled": True, "engine_kind": "codex", "endpoint_provider": "litellm"}
    )
    cfg_svc.list_runtime_profile_models = AsyncMock(return_value=["glm-5.4", "deepseek-v4.1-flash"])
    rich = await cfg_svc.list_agent_runtime_profile_model_choices("codex", user=user)
    assert [c["source"] for c in rich["choices"]] == ["hosted", "hosted", "byok", "chatgpt_plan"]
    assert rich["models"] == [
        "glm-5.4",
        "deepseek-v4.1-flash",
        "byok/mact_ds/deepseek-flash",
        "chatgpt/mact_cgpt/gpt-5.3-codex",
    ]
    assert rich["default_model"] == "glm-5.4"


def test_wave35_anthropic_ref_and_byok_all_engines() -> None:
    from astrabox.core.service.model_accounts.byok import (
        anthropic_model_ref,
        byok_gateway_base_url_for_engine,
        model_endpoint_key,
        parse_anthropic_model_ref,
    )
    from astrabox.providers.model_byok import UserByokModelEndpointProvider

    ref = anthropic_model_ref("mact_ant_1", "claude-sonnet-4-6")
    assert ref == "anthropic/mact_ant_1/claude-sonnet-4-6"
    assert parse_anthropic_model_ref(ref) == ("mact_ant_1", "claude-sonnet-4-6")
    assert parse_anthropic_model_ref("glm-5.4") is None
    assert model_endpoint_key(ref) == ("anthropic_api_key", "mact_ant_1")

    assert UserByokModelEndpointProvider.engine_kinds == frozenset()
    for kind in ("codex", "pi", "assistant", "hermes", "deepseek_harness", "dsh_superagent"):
        assert byok_gateway_base_url_for_engine("http://gw:4000", kind) == "http://gw:4000/v1"
        assert byok_gateway_base_url_for_engine("http://gw:4000/v1", kind) == "http://gw:4000/v1"
    assert byok_gateway_base_url_for_engine("http://gw:4000/v1", "claude_code") == "http://gw:4000"


@pytest.mark.asyncio
async def test_wave35_anthropic_dynamic_routing_and_claude_code_choices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator.agent_config_service import AgentConfigService
    from astrabox.core.service.orchestrator.engine import provisioning as provisioning_module
    from astrabox.providers.model_anthropic import (
        ANTHROPIC_API_BASE_URL,
        AnthropicAPIKeyModelEndpointProvider,
    )
    from astrabox.seams.model import ModelRequestContext, ResolvedModelAccess

    # 1. AnthropicAPIKeyModelEndpointProvider.resolve_session_access sets base_url + api_key kind
    prov = AnthropicAPIKeyModelEndpointProvider()
    monkeypatch.setattr(prov, "ensure_session_credential", AsyncMock(return_value="sk-ant-test"))
    resolved_direct = await prov.resolve_session_access(
        ResolvedModelAccess(
            configuration={},
            base_url="http://litellm.internal:4000",
            model_name="claude-sonnet-4-6",
            credential=None,
            credential_kind="bearer",
            endpoint_provider="litellm",
        ),
        context=ModelRequestContext(conversation_id="s-ant", user_id="u-1", account_id="mact_ant_1"),
    )
    assert resolved_direct.endpoint_provider == "anthropic_api_key"
    assert resolved_direct.base_url == ANTHROPIC_API_BASE_URL
    assert resolved_direct.credential_kind == "api_key"
    assert resolved_direct.credential == "sk-ant-test"

    # 2. session_model_access routes anthropic/<acc>/<model> cleanly with stripped model name
    monkeypatch.setattr(
        "astrabox.seams.model.model_endpoint_for_name",
        lambda name: prov if name == "anthropic_api_key" else MagicMock(),
    )

    class _FakePlatform:
        def resolve_model_access(self, cfg: dict[str, Any]) -> ResolvedModelAccess:
            return ResolvedModelAccess(
                configuration=dict(cfg),
                base_url="http://litellm.internal:4000",
                model_name=cfg.get("model_name") or "glm-5.4",
                credential="sk-gw",
                credential_kind="bearer",
                endpoint_provider="litellm",
            )

    tpl_cc = AgentView(
        agent_id="a-cc",
        name="Coding Agent",
        engine_kind="claude_code",
        model="glm-5.4",
        model_config={"endpoint_provider": "litellm", "model_name": "glm-5.4"},
    )
    resolved_cc = await provisioning_module.session_model_access(
        _FakePlatform(),
        tpl_cc,
        session_id="s-cc",
        user_id="u-1",
        session={"model_name": "anthropic/mact_ant_1/claude-sonnet-4-6"},
    )
    assert resolved_cc.endpoint_provider == "anthropic_api_key"
    assert resolved_cc.model_name == "claude-sonnet-4-6"
    assert resolved_cc.base_url == ANTHROPIC_API_BASE_URL
    assert resolved_cc.credential_kind == "api_key"

    # 3. claude-code gateway choices include hosted + byok + anthropic_api_key
    class _FakeSettings:
        model_endpoint_provider = "litellm"
        model_name = "glm-5.4"
        llm_model = "glm-5.4"

    monkeypatch.setattr(
        "astrabox.common.utils.settings.load_astrabox_settings",
        lambda: _FakeSettings(),
    )
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.byok.litellm_byok_server_config",
        lambda: ("http://litellm.internal:4000", "sk-master"),
    )
    fake_acct = MagicMock()
    fake_acct.list_byok_session_models = AsyncMock(
        return_value=[{"id": "byok/mact_ds/deepseek-flash", "display_name": "deepseek-flash (ds · DeepSeek)"}]
    )
    fake_acct.list_anthropic_session_models = AsyncMock(
        return_value=[{"id": "anthropic/mact_ant_1/claude-sonnet-4-6", "display_name": "Claude Sonnet 4.6 (work · Anthropic)"}]
    )
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.service.get_model_account_service",
        lambda: fake_acct,
    )
    cfg_svc = AgentConfigService.__new__(AgentConfigService)
    cfg_svc.get_runtime_profile = AsyncMock(
        return_value={"name": "claude-code", "enabled": True, "engine_kind": "claude_code", "endpoint_provider": "litellm"}
    )
    cfg_svc.list_runtime_profile_models = AsyncMock(return_value=["glm-5.4"])
    rich = await cfg_svc.list_agent_runtime_profile_model_choices("claude-code", user=UserContext(user_id="u-1", org_id="org-1"))
    assert [c["source"] for c in rich["choices"]] == ["hosted", "byok", "anthropic_api_key"]
    assert rich["models"] == [
        "glm-5.4",
        "byok/mact_ds/deepseek-flash",
        "anthropic/mact_ant_1/claude-sonnet-4-6",
    ]


@pytest.mark.asyncio
async def test_wave35_assistant_chat_runs_preflight_resolution() -> None:
    svc = SessionLifecycleService.__new__(SessionLifecycleService)
    called: list[tuple[str, str | None]] = []

    async def _fake_preflight(_user: Any, tpl: Any, req_model: str | None) -> str | None:
        called.append((tpl.agent_id, req_model))
        return "glm-5.4"

    svc._preflight_resolve_agent_session_model = _fake_preflight  # type: ignore[method-assign]
    svc._agent_config = MagicMock()
    svc._agent_config.resolve_session_harness = AsyncMock(
        return_value=AgentView(agent_id="asst-1", name="Assistant", engine_kind="assistant", model="stale-model")
    )
    svc._session_service = MagicMock()
    svc._session_service.record_user_profile = AsyncMock()
    captured_create: dict[str, Any] = {}

    async def _fake_create(_user: Any, **kwargs: Any) -> dict[str, Any]:
        captured_create.update(kwargs)
        return {
            "session_id": "s-asst",
            "session_kind": "assistant_chat",
            "engine_kind": "assistant",
            "environment_name": "test",
            "state": SessionState.READY.value,
            "sandbox_generation": "",
        }

    svc._session_service.create_session_record = _fake_create
    svc._start = AsyncMock()  # type: ignore[method-assign]
    svc._spawn_background_task = lambda coro, name=None: coro.close()  # type: ignore[assignment]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "astrabox.core.service.environment_access.require_environment_access",
            AsyncMock(),
        )
        await svc.create_session(
            UserContext(user_id="u-1", org_id="org-1"),
            permission_mode="default",
            session_kind="assistant_chat",
            workspace_ref={"kind": "assistant", "assistant_id": "asst-1"},
            owner_id="asst-1",
        )
    assert called == [("asst-1", None)]
    assert captured_create["model_name"] == "glm-5.4"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model_ref", "expected_provider", "expected_model"),
    [
        ("chatgpt/mact_123/gpt-6.3-astra", "chatgpt_plan", "gpt-6.3-astra"),
        ("byok/mact_456/deepseek-flash", "user_byok", "byok/mact_456/deepseek-flash"),
        ("anthropic/mact_789/claude-sonnet-4-6", "anthropic_api_key", "claude-sonnet-4-6"),
    ],
)
async def test_wave37_resolve_session_model_access_attaches_profile(
    monkeypatch: pytest.MonkeyPatch,
    model_ref: str,
    expected_provider: str,
    expected_model: str,
) -> None:
    from astrabox.core.service.orchestrator.engine.provisioning import session_model_access
    from astrabox.seams import model as model_seam

    fake_provider = MagicMock()
    fake_provider.credential_owner = "session_owner"
    fake_provider.describe_model = AsyncMock(return_value=model_seam.ModelProfile())

    async def _resolve_session_access(
        access: model_seam.ResolvedModelAccess, *, context: model_seam.ModelRequestContext
    ) -> model_seam.ResolvedModelAccess:
        _ = context
        return model_seam.ResolvedModelAccess(
            configuration={},
            base_url="https://example.invalid/v1",
            credential="tok-test",
            model_name=access.model_name,
            credential_kind="bearer",
            endpoint_provider=expected_provider,
            profile=None,
        )

    fake_provider.resolve_session_access = AsyncMock(side_effect=_resolve_session_access)
    monkeypatch.setattr(model_seam, "model_endpoint_for_name", lambda _name: fake_provider)

    platform = MagicMock()
    platform.resolve_model_access = MagicMock(
        return_value=model_seam.ResolvedModelAccess(
            configuration={},
            base_url="http://litellm.local",
            credential="sk-placeholder",
            model_name=model_ref,
            credential_kind="bearer",
            endpoint_provider="litellm",
            profile=None,
        )
    )
    template = MagicMock()
    template.model_config = {}
    template.engine_kind = "codex" if expected_provider == "chatgpt_plan" else "claude_code"

    resolved = await session_model_access(
        platform,
        template,
        session={"model_name": model_ref},
        session_id="sess-w37",
        user_id="user-w37",
    )
    assert resolved.endpoint_provider == expected_provider
    assert resolved.model_name == expected_model
    assert resolved.profile is not None
    assert model_seam.described_profile(resolved) == model_seam.ModelProfile()
    fake_provider.describe_model.assert_awaited_once_with(model_name=expected_model)


@pytest.mark.asyncio
async def test_wave37_session_inference_key_sets_and_reconciles_user_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json as _json
    import httpx
    from astrabox.providers import litellm_session_keys as lsk

    lsk.reset_session_key_cache()
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-master-test")
    monkeypatch.setattr(lsk, "session_signing_secret", lambda: "signing-secret-test")
    monkeypatch.setattr(
        "astrabox.providers.model.LiteLLMModelEndpointProvider.server_side_base_url",
        staticmethod(lambda: "http://litellm.local:4000"),
    )

    calls: list[tuple[str, str, dict[str, Any]]] = []
    mode = {"existing": False}

    def _handler(request: httpx.Request) -> httpx.Response:
        body = _json.loads(request.content.decode()) if request.content else {}
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/key/generate":
            if mode["existing"]:
                return httpx.Response(400, text="Key already exists")
            return httpx.Response(200, json={"key": body.get("key")})
        if request.url.path == "/key/info":
            return httpx.Response(
                200,
                json={"info": {"user_id": None, "metadata": {"astrabox_session_id": "sess-w37"}}},
            )
        if request.url.path == "/key/update":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    monkeypatch.setattr(
        lsk,
        "managed_async_client",
        lambda **_kw: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )

    key1 = await lsk.ensure_session_inference_key("sess-w37-new", user_id="user-123")
    assert key1.startswith("sk-astrabox-session-")
    gen = next(c for c in calls if c[1] == "/key/generate")
    assert gen[2]["user_id"] == "user-123"
    assert gen[2]["metadata"]["astrabox_user_id"] == "user-123"

    calls.clear()
    lsk.reset_session_key_cache()
    mode["existing"] = True
    await lsk.ensure_session_inference_key("sess-w37-old", user_id="user-456")
    upd = next(c for c in calls if c[1] == "/key/update")
    assert upd[2]["user_id"] == "user-456"
    assert upd[2]["metadata"]["astrabox_user_id"] == "user-456"


@pytest.mark.asyncio
async def test_wave37_session_model_access_mints_litellm_session_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator.engine.provisioning import session_model_access
    from astrabox.seams import model as model_seam

    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-master-test")
    fake_provider = MagicMock()
    fake_provider.credential_owner = "deployment"
    fake_provider.describe_model = AsyncMock(return_value=model_seam.ModelProfile())
    fake_provider.ensure_session_credential = AsyncMock(return_value="sk-astrabox-session-abc")
    monkeypatch.setattr(model_seam, "model_endpoint_for_name", lambda _name: fake_provider)

    fake_acc_svc = MagicMock()
    fake_acc_svc.release_session_account = AsyncMock()
    monkeypatch.setattr(
        "astrabox.core.service.model_accounts.service.get_model_account_service",
        lambda: fake_acc_svc,
    )

    platform = MagicMock()
    platform.resolve_model_access = MagicMock(
        return_value=model_seam.ResolvedModelAccess(
            configuration={},
            base_url="http://litellm.local",
            credential="sk-astrabox-sandbox-shared",
            model_name="glm-5.4",
            credential_kind="bearer",
            endpoint_provider="litellm",
            profile=None,
        )
    )
    template = MagicMock()
    template.model_config = {}

    resolved = await session_model_access(
        platform,
        template,
        session={"model_name": "glm-5.4"},
        session_id="sess-litellm-1",
        user_id="user-litellm-1",
    )
    assert resolved.credential == "sk-astrabox-session-abc"
    assert resolved.profile is not None
    fake_provider.ensure_session_credential.assert_awaited_once()
    ctx = fake_provider.ensure_session_credential.call_args.kwargs["context"]
    assert ctx.conversation_id == "sess-litellm-1"
    assert ctx.user_id == "user-litellm-1"
    assert ctx.prefer_existing_credential is True


@pytest.mark.asyncio
async def test_preflight_preserves_open_gateway_wildcard_model_and_enforces_strict_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    class _FakeSettings:
        model_endpoint_provider = "litellm"
        model_name = ""
        llm_model = ""

    monkeypatch.setattr(
        "astrabox.common.utils.settings.load_astrabox_settings",
        lambda: _FakeSettings(),
    )

    user = UserContext(user_id="u-open", org_id="org-1")
    session = {
        "session_id": "s-open",
        "user_id": "u-open",
        "session_kind": "agent_chat",
        "state": SessionState.READY.value,
        "agent_id": "a-open",
        "agent_state": "ACTIVE",
        "engine_kind": "claude_code",
    }
    svc, _, _ = _make_lifecycle_service(
        session,
        profile={"endpoint_provider": "litellm", "engine_kind": "claude_code"},
        gateway_models=["anthropic/deepseek-flash", "deepseek-flash"],
    )
    svc._agent_config.list_agent_runtime_profile_model_choices = AsyncMock(
        return_value={
            "models": ["anthropic/deepseek-flash", "deepseek-flash"],
            "default_model": "deepseek-flash",
        }
    )

    # 1. Open gateway preserves explicit wildcard model route
    monkeypatch.delenv("ASTRABOX_CLOUD_MODELS_CATALOG_JSON", raising=False)
    tpl_wildcard = AgentView(
        agent_id="a-open",
        name="Claude Code",
        runtime_profile_name="default",
        engine_kind="claude_code",
        model="openai-compatible/stub-model",
    )
    assert await svc._preflight_resolve_agent_session_model(user, tpl_wildcard, None) is None

    # 2. Open gateway picks default_model when template model is blank
    tpl_blank = AgentView(
        agent_id="a-open",
        name="Claude Code",
        runtime_profile_name="default",
        engine_kind="claude_code",
        model="",
    )
    assert (
        await svc._preflight_resolve_agent_session_model(user, tpl_blank, None)
        == "deepseek-flash"
    )

    # 3. Open gateway replaces an unavailable user-scoped ref
    tpl_stale_byok = AgentView(
        agent_id="a-open",
        name="Claude Code",
        runtime_profile_name="default",
        engine_kind="claude_code",
        model="byok/mact_old/model",
    )
    assert (
        await svc._preflight_resolve_agent_session_model(user, tpl_stale_byok, None)
        == "deepseek-flash"
    )

    # 4. Strict catalog replaces a template model outside the allowlist
    monkeypatch.setenv(
        "ASTRABOX_CLOUD_MODELS_CATALOG_JSON",
        json.dumps([{"id": "glm-5.4"}]),
    )
    svc._agent_config.list_agent_runtime_profile_model_choices = AsyncMock(
        return_value={
            "models": ["glm-5.4"],
            "default_model": "glm-5.4",
        }
    )
    tpl_unlisted = AgentView(
        agent_id="a-open",
        name="Claude Code",
        runtime_profile_name="default",
        engine_kind="claude_code",
        model="claude-sonnet-4-5",
    )
    assert (
        await svc._preflight_resolve_agent_session_model(user, tpl_unlisted, None)
        == "glm-5.4"
    )


