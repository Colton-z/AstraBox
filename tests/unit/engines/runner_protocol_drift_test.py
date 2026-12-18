"""Runner wire contract incompatibilities and malformed frame decoding."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from astrabox.core.service.orchestrator import runtime_ensure, sandbox_runner
from astrabox.core.service.orchestrator.engine import claude_code_runtime, runner_link
from astrabox.core.service.orchestrator.engine.claude_runtime_client import ClaudeRuntimeClient
from astrabox.core.service.orchestrator.engine.hermes_runtime_client import interaction_contract
from astrabox.core.service.orchestrator.engine.runner_link import (
    RUNNER_PROTOCOL,
    REQUIRED_RUNNER_WIRE_CAPABILITIES,
    RunnerLink,
    RunnerLinkError,
    RunnerProtocolIncompatibleError,
    _engine_requirements,
    _validate_runner_engine_contract,
)
from astrabox.core.service.orchestrator.engine.runtime import (
    RuntimeProtocolError,
)
from astrabox.core.service.orchestrator.runtime_ensure import RuntimeEnsure
from astrabox.core.service.orchestrator.session_runtime import platform as runtime_platform
from astrabox.core.service.orchestrator.session_runtime.feed import SessionFeed
from astrabox.core.service.orchestrator.session_runtime.host import (
    ConnectedRuntime,
    ReaderHost,
    RuntimeGone,
)
from astrabox.core.service.orchestrator.session_runtime.platform import PlatformRuntimeConnector
from astrabox.core.service.orchestrator.session_runtime.reader import ReaderHooks
from astrabox.persistence.repository.session_runtime_repository import FactBatch, ReaderLease
from astrabox.seams.sandbox_data import SandboxEndpoint


class _FakeFrameLink:
    """Minimal RunnerLink double serving fixed frames to ClaudeRuntimeClient."""

    def __init__(self, frames: list[dict[str, Any]], *, snapshot: dict[str, Any] | None = None) -> None:
        self._frames = list(frames)
        self._snapshot = snapshot or {}
        self.protocol_fault: str | None = None
        self.closed = False

    @property
    def is_live(self) -> bool:
        return not self.closed

    async def frames(self) -> AsyncIterator[dict[str, Any]]:
        for frame in self._frames:
            yield frame

    async def state(self) -> dict[str, Any]:
        return dict(self._snapshot)

    async def acknowledge_persisted(self, _up_to_seq: int) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


def _valid_engine_contract(**overrides: Any) -> dict[str, Any]:
    contract: dict[str, Any] = {
        "adapter": "claude_code",
        "control_request_subtypes": [
            "apply_flag_settings",
            "get_settings",
            "mcp_toggle",
            "mcp_reconnect",
            "mcp_status",
        ],
        "sdk_version": "0.1.0",
        "accepted_option_keys": [],
        "permission_modes": ["default"],
        "wire_capabilities": list(REQUIRED_RUNNER_WIRE_CAPABILITIES),
    }
    contract.update(overrides)
    return contract


def _hooks() -> ReaderHooks:
    async def nothing(*_args: Any) -> None:
        return None

    async def same(item: Any) -> Any:
        return item

    return ReaderHooks(prepare=same, committed=nothing, status=nothing, permission_mode=nothing)


def test_wire_protocol_and_capability_constants_stay_in_sync() -> None:
    assert sandbox_runner.RUNNER_PROTOCOL == runner_link.RUNNER_PROTOCOL
    assert set(REQUIRED_RUNNER_WIRE_CAPABILITIES).issubset(sandbox_runner.RUNNER_WIRE_CAPABILITIES)
    contract = sandbox_runner._runner_engine_contract()
    assert set(REQUIRED_RUNNER_WIRE_CAPABILITIES).issubset(contract["wire_capabilities"])


def test_handshake_rejects_runner_missing_wire_capabilities() -> None:
    reqs = _engine_requirements([], permission_mode="default")

    legacy_contract = _valid_engine_contract()
    legacy_contract.pop("wire_capabilities")
    with pytest.raises(RunnerProtocolIncompatibleError, match="wire capabilities") as missing_exc:
        _validate_runner_engine_contract({"engine_contract": legacy_contract}, reqs)
    assert isinstance(missing_exc.value, RunnerLinkError)
    assert isinstance(missing_exc.value, RuntimeProtocolError)
    assert missing_exc.value.retryable is False

    partial_contract = _valid_engine_contract(wire_capabilities=[])
    with pytest.raises(RunnerProtocolIncompatibleError, match="error_process_report"):
        _validate_runner_engine_contract({"engine_contract": partial_contract}, reqs)


def test_runner_engine_contract_validates_host_wire_capabilities() -> None:
    contract = sandbox_runner._runner_engine_contract()
    sandbox_runner._validate_host_engine_requirements(
        {
            "adapter": "claude_code",
            "required_option_keys": [],
            "permission_mode": "default",
            "required_wire_capabilities": list(REQUIRED_RUNNER_WIRE_CAPABILITIES),
        },
        contract,
    )
    with pytest.raises(sandbox_runner.RunnerProtocolError, match="wire capabilities"):
        sandbox_runner._validate_host_engine_requirements(
            {
                "adapter": "claude_code",
                "required_option_keys": [],
                "permission_mode": "default",
                "required_wire_capabilities": ["error_process_report", "future_frame_v99"],
            },
            contract,
        )


async def test_route_rejects_protocol_mismatch_as_runtime_protocol_error() -> None:
    link = RunnerLink(SandboxEndpoint(url="http://127.0.0.1:8000"), activation_token="tok-1")
    loop = asyncio.get_running_loop()

    link._prepared = loop.create_future()
    with pytest.raises(RunnerProtocolIncompatibleError, match="protocol mismatch"):
        await link._route({"op": "prepared", "protocol": "astrabox.runner-wire.v99"}, ws=object())
    assert link._prepared.done()
    assert isinstance(link._prepared.exception(), RuntimeProtocolError)

    link._hello = loop.create_future()
    with pytest.raises(RunnerProtocolIncompatibleError, match="protocol mismatch"):
        await link._route({"op": "hello", "protocol": "astrabox.runner-wire.v99"}, ws=object())
    assert link._hello.done()
    assert isinstance(link._hello.exception(), RuntimeProtocolError)


async def test_attach_does_not_fall_back_to_configure_on_protocol_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_enter(self: RunnerLink) -> RunnerLink:
        return self

    async def incompatible_attach(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RunnerProtocolIncompatibleError("runner image lacks error_process_report")

    configure_called = False

    async def unexpected_configure(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal configure_called
        configure_called = True
        raise AssertionError("configure must not run after protocol incompatibility")

    monkeypatch.setattr(RunnerLink, "__aenter__", fake_enter)
    monkeypatch.setattr(RunnerLink, "attach", incompatible_attach)
    monkeypatch.setattr(claude_code_runtime, "_connect_runner_engine_client", unexpected_configure)

    with pytest.raises(RuntimeProtocolError, match="error_process_report"):
        await claude_code_runtime._attach_runner_engine_client(
            SandboxEndpoint(url="http://127.0.0.1:8000"),
            activation_token="tok-1",
            session_id="sess-1",
            sdk_options={"permission_mode": "default"},
            transcript_store={"base_url": "http://store"},
            sandbox_death_notice={"url": "http://death"},
        )
    assert configure_called is False


@pytest.mark.parametrize(
    "bad_frame",
    [
        pytest.param(
            {"op": "error", "seq": 1, "error_class": "ProcessError", "detail": "Command failed with exit code 143"},
            id="error-missing-process",
        ),
        pytest.param({"op": "status", "seq": 1, "state": "unexpected_state"}, id="unknown-status"),
        pytest.param({"op": "status", "seq": 1, "state": "background", "tasks": "not-a-list"}, id="bad-tasks-type"),
        pytest.param(
            {"op": "status", "seq": 1, "state": "background", "tasks": [{"description": "missing id"}]},
            id="bad-task-entry",
        ),
        pytest.param(
            {"op": "interaction_closed", "seq": 1, "interaction_id": "i1", "reason": "unknown"},
            id="bad-interaction-closed",
        ),
        pytest.param({"op": "input_completed", "seq": 1}, id="input-completed-no-id"),
        pytest.param({"op": "input_refused", "seq": 1}, id="input-refused-no-id"),
        pytest.param({"op": "status", "seq": "bad", "state": "idle"}, id="non-int-seq"),
    ],
)
async def test_claude_client_events_raises_runtime_protocol_error_on_bad_frames(
    monkeypatch: pytest.MonkeyPatch,
    bad_frame: dict[str, Any],
) -> None:
    async def no_children(client: ClaudeRuntimeClient) -> None:
        client._children_restored = True

    monkeypatch.setattr(ClaudeRuntimeClient, "_restore_children", no_children)
    client = ClaudeRuntimeClient(
        cast(Any, _FakeFrameLink([bad_frame])),
        session_id="sess-1",
        hello={"boot_id": "boot-1", "protocol": RUNNER_PROTOCOL, "engine_contract": _valid_engine_contract()},
        resume_session_key=None,
    )
    with pytest.raises(RuntimeProtocolError):
        async for _ in client.events(after=None):
            pass


async def test_claude_client_init_and_state_reject_contract_violations() -> None:
    with pytest.raises(RuntimeProtocolError, match="boot id"):
        ClaudeRuntimeClient(
            cast(Any, _FakeFrameLink([])),
            session_id="sess-1",
            hello={},
            resume_session_key=None,
        )

    with pytest.raises(RuntimeProtocolError, match="last_delivery_sequence"):
        ClaudeRuntimeClient(
            cast(Any, _FakeFrameLink([])),
            session_id="sess-1",
            hello={"boot_id": "boot-1", "last_delivery_sequence": "not-an-int"},
            resume_session_key=None,
        )

    missing_unpersisted = ClaudeRuntimeClient(
        cast(Any, _FakeFrameLink([], snapshot={"boot_id": "boot-1", "last_seq": 0})),
        session_id="sess-1",
        hello={"boot_id": "boot-1"},
        resume_session_key=None,
    )
    with pytest.raises(RuntimeProtocolError, match="first_unpersisted_event_seq"):
        await missing_unpersisted.state()

    orphan_interaction = ClaudeRuntimeClient(
        cast(
            Any,
            _FakeFrameLink(
                [],
                snapshot={
                    "boot_id": "boot-1",
                    "last_seq": 1,
                    "first_unpersisted_event_seq": None,
                    "pending_interactions": [{"interaction_id": "i1", "tool_name": "Bash", "tool_input": {}}],
                },
            ),
        ),
        session_id="sess-1",
        hello={"boot_id": "boot-1"},
        resume_session_key=None,
    )
    with pytest.raises(RuntimeProtocolError, match="without an open response"):
        await orphan_interaction.state()


async def test_recv_loop_records_protocol_fault_on_malformed_wire_frame() -> None:
    link = RunnerLink(SandboxEndpoint(url="http://127.0.0.1:8000"), activation_token="tok-1")

    class _FakeWs:
        def __init__(self, payloads: list[str]) -> None:
            self._payloads = payloads

        def __aiter__(self) -> AsyncIterator[str]:
            async def _gen() -> AsyncIterator[str]:
                for item in self._payloads:
                    yield item

            return _gen()

        async def close(self) -> None:
            return None

    ws = _FakeWs([json.dumps({"op": "gap", "after_sequence": -1, "last_sequence": 0})])
    await link._recv_loop(ws, 0)
    assert link.protocol_fault is not None
    assert "malformed runner journal gap" in link.protocol_fault

    client = ClaudeRuntimeClient(
        link,
        session_id="sess-1",
        hello={"boot_id": "boot-1"},
        resume_session_key=None,
    )
    with pytest.raises(RuntimeProtocolError, match="malformed runner journal gap"):
        async for _ in client.events(after=None):
            pass


def test_hermes_interaction_contract_raises_runtime_protocol_error() -> None:
    with pytest.raises(RuntimeProtocolError, match="prompt kind"):
        interaction_contract({"prompt_id": "p1", "kind": "unknown_kind"})

    with pytest.raises(RuntimeProtocolError, match="no choice"):
        interaction_contract({"prompt_id": "p1", "kind": "approval", "choices": ["weird_choice"]})


class _InMemoryReaderRepo:
    """Minimal SessionRuntimeRepository double for ReaderHost + SessionReader tests."""

    def __init__(self, *, has_pending: bool = False) -> None:
        self.generations: dict[str, int] = {}
        self.recorded: list[FactBatch] = []
        self.has_pending = has_pending

    async def claim_reader(
        self, session_id: str, *, owner: str, ttl_s: float
    ) -> ReaderLease:
        _ = ttl_s
        gen = self.generations.get(session_id, 0) + 1
        self.generations[session_id] = gen
        return ReaderLease(session_id=session_id, owner=owner, generation=gen)

    async def renew_reader(self, lease: ReaderLease, *, ttl_s: float) -> bool:
        _ = ttl_s
        return self.generations.get(lease.session_id) == lease.generation

    async def release_reader(self, _lease: ReaderLease) -> None:
        return None

    async def resume_point(self, _session_id: str) -> tuple[int, Any]:
        return 0, None

    async def pending_inputs(self, _session_id: str) -> list[Any]:
        return []

    async def undelivered_inputs(self, _session_id: str) -> list[Any]:
        return []

    async def pending_controls(self, _lease: ReaderLease) -> list[Any]:
        return []

    async def pending_answers(self, _session_id: str) -> list[Any]:
        return []

    async def open_response_ids(self, _session_id: str) -> list[str]:
        return []

    async def open_input_ids(self, _session_id: str) -> list[str]:
        return []

    async def reclaim_unadmitted_and_has_pending(self, _session_id: str) -> bool:
        return self.has_pending

    async def record(
        self, lease: ReaderLease, batch: FactBatch, *, ttl_s: float
    ) -> bool:
        _ = (lease, ttl_s)
        self.recorded.append(batch)
        return True


@pytest.mark.parametrize("mode", ["stream_legacy_error", "connect_incompatible"])
async def test_reader_host_halts_once_on_protocol_error_without_reconnecting(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    async def no_children(client: ClaudeRuntimeClient) -> None:
        client._children_restored = True

    monkeypatch.setattr(ClaudeRuntimeClient, "_restore_children", no_children)
    session_id = f"s-proto-{mode}"
    connect_calls = 0

    class _Connector:
        async def connect(self, sid: str) -> ConnectedRuntime:
            nonlocal connect_calls
            connect_calls += 1
            if mode == "connect_incompatible":
                raise RunnerProtocolIncompatibleError("runner image lacks error_process_report")
            client = ClaudeRuntimeClient(
                cast(
                    Any,
                    _FakeFrameLink(
                        [
                            {
                                "op": "error",
                                "seq": 1,
                                "error_class": "ProcessError",
                                "detail": "Command failed with exit code 143",
                            }
                        ]
                    ),
                ),
                session_id=sid,
                hello={"boot_id": "boot-1"},
                resume_session_key=None,
            )
            return ConnectedRuntime(
                client=client,
                sandbox_id="sb-1",
                sandbox_handle=SimpleNamespace(),
                runtime_identity={},
                engine_kind="claude_code",
            )

        async def replace(self, _sid: str) -> None:
            return None

        async def release(self, _sid: str) -> None:
            return None

        async def sessions_needing_readers(self) -> list[str]:
            return []

    async def committed(*_args: Any) -> None:
        return None

    feed = SessionFeed()
    repo = _InMemoryReaderRepo()
    host = ReaderHost(
        repo=cast(Any, repo),
        feed=feed,
        connector=_Connector(),
        hooks=lambda *_: _hooks(),
        committed=committed,
    )
    try:
        await host.ensure(session_id)
        async with asyncio.timeout(5.0):
            while host.reads(session_id):
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.05)

        assert connect_calls == 1
        assert repo.generations[session_id] == 1
        protocol_errors = [batch.protocol_error for batch in repo.recorded if batch.protocol_error]
        assert len(protocol_errors) == 1
    finally:
        await host.stop()


async def test_runtime_ensure_flags_legacy_runner_handshake_for_replacement() -> None:
    session_updates: list[dict[str, Any]] = []

    class _SessionsRepo:
        async def update_session(self, _sid: str, values: dict[str, Any]) -> None:
            session_updates.append(dict(values))

    ensure = RuntimeEnsure(
        runtime_manager=cast(Any, SimpleNamespace()),
        sessions_repo=cast(Any, _SessionsRepo()),
        agent_config=cast(Any, SimpleNamespace()),
        agent_repo=cast(Any, SimpleNamespace()),
        sandbox_lifecycle_service=cast(Any, SimpleNamespace()),
    )
    dead_probe = AsyncMock(return_value=False)
    ensure._sandbox_data_plane_dead = dead_probe  # type: ignore[method-assign]
    ensure._ensure_lightweight_runtime_for_turn = AsyncMock(  # type: ignore[method-assign]
        side_effect=RunnerProtocolIncompatibleError("runner image lacks error_process_report")
    )

    session = {
        "session_id": "s-legacy",
        "sandbox_id": "sb-legacy",
        "engine_session_key": "claude-key-1",
    }
    result = await ensure._attach_runtime_for_turn(
        session=session,
        sandbox_id="sb-legacy",
        engine_session_key="claude-key-1",
        workspace_plan=SimpleNamespace(engine_kind="claude_code"),
        session_kind="agent_chat",
        runtime_identity={},
        log_context="test",
    )
    assert result.protocol_incompatible is True
    assert result.sandbox_gone is False
    assert result.refusal is None
    assert dead_probe.await_count == 0
    assert session_updates and session_updates[-1]["runtime_unavailable"] is True

    ensure._ensure_lightweight_runtime_for_turn = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeProtocolError("non-runner protocol violation")
    )
    with pytest.raises(RuntimeProtocolError, match="non-runner protocol violation"):
        await ensure._attach_runtime_for_turn(
            session=dict(session),
            sandbox_id="sb-legacy",
            engine_session_key="claude-key-1",
            workspace_plan=SimpleNamespace(engine_kind="claude_code"),
            session_kind="agent_chat",
            runtime_identity={},
            log_context="test",
        )


async def test_platform_connector_maps_protocol_incompatible_to_runtime_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def _noop_lock(_sid: str) -> AsyncIterator[None]:
        yield

    monkeypatch.setattr(
        runtime_platform,
        "get_persistence",
        lambda: SimpleNamespace(coordination=SimpleNamespace(runtime_lock=_noop_lock)),
    )

    sessions = SimpleNamespace(
        get_session=AsyncMock(
            return_value={
                "session_id": "s-legacy",
                "user_id": "u1",
                "state": "READY",
                "session_kind": "agent_chat",
                "sandbox_id": "sb-legacy",
            }
        )
    )
    facts = _InMemoryReaderRepo()
    runtime_ensure_stub = SimpleNamespace(
        ensure_runtime=AsyncMock(
            return_value=runtime_ensure._RuntimeEnsureResult(
                status="attach_failed",
                protocol_incompatible=True,
                error_text="runner image lacks error_process_report",
            )
        )
    )
    connector = PlatformRuntimeConnector(
        sessions=cast(Any, sessions),
        facts=cast(Any, facts),
        runtime_ensure=runtime_ensure_stub,
        runtime_manager=SimpleNamespace(),
        replace=AsyncMock(),
    )

    with pytest.raises(RuntimeGone) as gone:
        await connector.connect("s-legacy")
    assert gone.value.reason == "runner_protocol_incompatible"


@pytest.mark.parametrize("has_pending", [True, False])
async def test_reader_host_replaces_incompatible_box_only_when_inputs_wait(
    has_pending: bool,
) -> None:
    replace_calls: list[str] = []

    class _Connector:
        async def connect(self, sid: str) -> ConnectedRuntime:
            raise RuntimeGone(sid, reason="runner_protocol_incompatible")

        async def replace(self, sid: str) -> None:
            replace_calls.append(sid)

        async def release(self, _sid: str) -> None:
            return None

        async def sessions_needing_readers(self) -> list[str]:
            return []

    async def committed(*_args: Any) -> None:
        return None

    feed = SessionFeed()
    repo = _InMemoryReaderRepo(has_pending=has_pending)
    host = ReaderHost(
        repo=cast(Any, repo),
        feed=feed,
        connector=_Connector(),
        hooks=lambda *_: _hooks(),
        committed=committed,
    )
    session_id = f"s-gone-{has_pending}"
    try:
        await host.ensure(session_id)
        async with asyncio.timeout(5.0):
            while host.reads(session_id):
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.05)

        assert replace_calls == ([session_id] if has_pending else [])
    finally:
        await host.stop()
