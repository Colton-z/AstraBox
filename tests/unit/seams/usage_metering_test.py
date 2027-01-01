"""Unit tests for the usage metering seam, turn admission extension, and lifecycle hooks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.engine.runtime import RuntimeInput
from astrabox.core.service.orchestrator.expiration_watcher import ExpirationWatcher
from astrabox.core.service.orchestrator.runtime.storage import mounts as mounts_mod
from astrabox.core.service.orchestrator.runtime_manager import RemoteAgentRuntimeManager
from astrabox.core.service.orchestrator.session_runtime.host import ConnectedRuntime
from astrabox.core.service.orchestrator.session_runtime.platform import (
    reader_hooks,
    summarize_llm_usage,
)
from astrabox.core.service.orchestrator.session_runtime.reader import InputPreparationRefused
from astrabox.observability import metrics as metrics_mod
from astrabox.persistence.repository.session_runtime_repository import FactBatch, ResponseEnd
from astrabox.providers import USAGE_METERING_GROUP, load_entry_point_providers
from astrabox.seams import admission as admission_mod
from astrabox.seams.admission import (
    ADMISSION_KIND_TURN,
    AdmissionController,
    AdmissionDecision,
    AdmissionRequest,
    AllowAllAdmissionController,
    check_turn_admission,
    enforce_turn_admission,
    register_admission_controller,
)
from astrabox.seams.sandbox import SandboxCreateSpec
from astrabox.seams.sandbox_disposal import SandboxDestruction
from astrabox.seams.usage_metering import (
    USAGE_KIND_API_REQUEST,
    USAGE_KIND_LLM_USAGE,
    USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
    NoopUsageMeteringSink,
    UsageEvent,
    UsageMeteringSink,
    build_usage_event_id,
    emit_usage_event,
    get_usage_metering_sink,
    is_usage_metering_enabled,
    register_usage_metering_sink,
    reset_usage_metering_sink,
)


class _RecordingSink:
    """Structural UsageMeteringSink implementation for tests."""

    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def emit(self, event: UsageEvent) -> None:
        self.events.append(event)


class _FailingSink:
    async def emit(self, event: UsageEvent) -> None:
        raise RuntimeError(f"sink boom for {event.event_id}")


class _LegacyAdmissionController(AdmissionController):
    async def check(self, request: AdmissionRequest) -> AdmissionDecision:
        return AdmissionDecision.deny("legacy check deny")


class _TurnDenyingController(AdmissionController):
    def __init__(self, reason: str, retry_after_seconds: float | None = None) -> None:
        self._reason = reason
        self._retry_after_seconds = retry_after_seconds
        self.requests: list[AdmissionRequest] = []

    async def check(self, request: AdmissionRequest) -> AdmissionDecision:
        return AdmissionDecision.allow()

    async def check_turn_admission(self, request: AdmissionRequest) -> AdmissionDecision:
        self.requests.append(request)
        return AdmissionDecision.deny(
            self._reason,
            retry_after_seconds=self._retry_after_seconds,
        )


class _RaisingTurnController(AdmissionController):
    async def check(self, request: AdmissionRequest) -> AdmissionDecision:
        return AdmissionDecision.allow()

    async def check_turn_admission(self, request: AdmissionRequest) -> AdmissionDecision:
        raise RuntimeError("policy backend unavailable")


@pytest.fixture(autouse=True)
def _reset_seams() -> Any:
    reset_usage_metering_sink()
    previous_controller = admission_mod.get_admission_controller()
    register_admission_controller(AllowAllAdmissionController())
    metrics_mod.reset_for_tests()
    try:
        yield
    finally:
        reset_usage_metering_sink()
        register_admission_controller(previous_controller)
        metrics_mod.reset_for_tests()


def _make_spec(**overrides: Any) -> SandboxCreateSpec:
    defaults: dict[str, Any] = {
        "session_id": "sess-1",
        "assignment_id": "assign-1",
        "environment_name": "dev",
        "resource_limits": {"cpu": "1", "memory": "2Gi"},
        "resource_requests": {"cpu": "250m", "memory": "512Mi"},
    }
    defaults.update(overrides)
    return SandboxCreateSpec(**defaults)


def test_usage_event_validation_and_event_id_determinism() -> None:
    for kind, unit in (
        (USAGE_KIND_SANDBOX_RUNTIME_SECONDS, "seconds"),
        (USAGE_KIND_LLM_USAGE, "tokens"),
        (USAGE_KIND_API_REQUEST, "requests"),
    ):
        event = UsageEvent(
            event_id=build_usage_event_id(kind, "subj", "1"),
            occurred_at="2026-12-28T00:00:00+00:00",
            user_id="user-1",
            org_id="org-1",
            session_id="sess-1",
            sandbox_id="sb-1",
            agent_id="agent-1",
            kind=kind,  # type: ignore[arg-type]
            quantity=5,
            unit=unit,
            metadata={"k": "v"},
        )
        assert isinstance(event.quantity, float)
        assert event.quantity == 5.0
        assert event.event_id.startswith("uev_")

    id_a = build_usage_event_id(USAGE_KIND_LLM_USAGE, "sess-1", "resp-1")
    id_b = build_usage_event_id(USAGE_KIND_LLM_USAGE, "sess-1", "resp-1")
    id_c = build_usage_event_id(USAGE_KIND_LLM_USAGE, "sess-1", "resp-2")
    assert id_a == id_b
    assert id_a != id_c

    with pytest.raises(ValueError):
        UsageEvent(
            event_id=" ",
            occurred_at="2026-12-28T00:00:00+00:00",
            user_id="u",
            kind="api_request",
            quantity=1,
            unit="requests",
        )
    with pytest.raises(ValueError):
        UsageEvent(
            event_id="e-1",
            occurred_at="",
            user_id="u",
            kind="api_request",
            quantity=1,
            unit="requests",
        )
    with pytest.raises(ValueError):
        UsageEvent(
            event_id="e-1",
            occurred_at="2026-12-28T00:00:00+00:00",
            user_id="u",
            kind="unknown_kind",  # type: ignore[arg-type]
            quantity=1,
            unit="requests",
        )
    for bad_qty in (True, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            UsageEvent(
                event_id="e-1",
                occurred_at="2026-12-28T00:00:00+00:00",
                user_id="u",
                kind="api_request",
                quantity=bad_qty,
                unit="requests",
            )


@pytest.mark.asyncio
async def test_registry_default_noop_registration_and_fail_open_emit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert isinstance(get_usage_metering_sink(), NoopUsageMeteringSink)
    assert not is_usage_metering_enabled()

    sample = UsageEvent(
        event_id=build_usage_event_id(USAGE_KIND_API_REQUEST, "req-1"),
        occurred_at="2026-12-28T00:00:00+00:00",
        user_id="user-1",
        kind="api_request",
        quantity=1,
        unit="requests",
    )
    await emit_usage_event(sample)

    with pytest.raises(RuntimeError, match="UsageMeteringSink"):
        register_usage_metering_sink(object())  # type: ignore[arg-type]

    sink = _RecordingSink()
    assert isinstance(sink, UsageMeteringSink)
    register_usage_metering_sink(sink)
    assert is_usage_metering_enabled()
    assert get_usage_metering_sink() is sink

    await emit_usage_event(sample)
    assert sink.events == [sample]

    register_usage_metering_sink(_FailingSink())
    with caplog.at_level("WARNING"):
        await emit_usage_event(sample)
    assert any(sample.event_id in rec.getMessage() for rec in caplog.records)


@pytest.mark.asyncio
async def test_turn_admission_backward_compat_enforcement_and_fail_open() -> None:
    req = AdmissionRequest(
        kind=ADMISSION_KIND_TURN,
        user_id="user-1",
        session_id="sess-1",
        agent_id="agent-1",
    )
    assert (await check_turn_admission(req)).allowed is True

    register_admission_controller(_LegacyAdmissionController())
    assert (await admission_mod.check_admission(req)).allowed is False
    assert (await check_turn_admission(req)).allowed is True

    controller = _TurnDenyingController("insufficient balance", retry_after_seconds=30.0)
    register_admission_controller(controller)
    with pytest.raises(APIError) as exc_info:
        await enforce_turn_admission(req)
    assert exc_info.value.code == "ADMISSION_DENIED"
    assert exc_info.value.status_code == 429
    assert exc_info.value.message == "insufficient balance"
    assert exc_info.value.data == {
        "admission_kind": ADMISSION_KIND_TURN,
        "retry_after_seconds": 30.0,
    }
    assert controller.requests == [req]

    snap = metrics_mod.snapshot()
    denied = [c for c in snap["counters"] if c["name"] == metrics_mod.METRIC_ADMISSION_DENIED]
    accepted = [c for c in snap["counters"] if c["name"] == metrics_mod.METRIC_INPUTS_ACCEPTED]
    assert denied == [
        {
            "name": metrics_mod.METRIC_ADMISSION_DENIED,
            "labels": {"kind": ADMISSION_KIND_TURN},
            "value": 1.0,
        }
    ]
    assert accepted == []

    register_admission_controller(_RaisingTurnController())
    assert (await check_turn_admission(req)).allowed is True


@pytest.mark.asyncio
async def test_create_sandbox_with_storage_emits_created_event_only_for_new_boxes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator.runtime import sandbox_quota

    backend = SimpleNamespace(
        name="fake_backend",
        supports_correlated_create=False,
        supports_inventory_listing=False,
        create_sandbox=AsyncMock(return_value=SimpleNamespace(id="sb-100")),
    )
    spec = _make_spec()

    await mounts_mod.create_sandbox_with_storage(
        backend, spec, reason="conversation", user_id="u-1", org_id="org-1", agent_id="agt-1",
    )

    sink = _RecordingSink()
    register_usage_metering_sink(sink)
    await mounts_mod.create_sandbox_with_storage(
        backend, spec, reason="conversation", user_id="u-1", org_id="org-1", agent_id="agt-1",
    )
    assert len(sink.events) == 1
    created = sink.events[0]
    assert created.kind == USAGE_KIND_SANDBOX_RUNTIME_SECONDS
    assert created.quantity == 0.0
    assert created.unit == "seconds"
    assert created.user_id == "u-1"
    assert created.org_id == "org-1"
    assert created.agent_id == "agt-1"
    assert created.session_id == "sess-1"
    assert created.sandbox_id == "sb-100"
    assert created.metadata["phase"] == "created"
    assert created.metadata["reason"] == "conversation"
    assert created.metadata["backend"] == "fake_backend"
    assert created.metadata["assignment_id"] == "assign-1"
    assert created.event_id == build_usage_event_id(
        USAGE_KIND_SANDBOX_RUNTIME_SECONDS, "sandbox_created", "sb-100", "assign-1",
    )

    # Correlated recovery reuses an existing box and emits no second create marker.
    recover_backend = SimpleNamespace(
        name="fake_backend",
        supports_correlated_create=True,
        supports_inventory_listing=True,
        find_sandbox_by_assignment=AsyncMock(return_value=SimpleNamespace(sandbox_id="sb-100", metadata={})),
        create_sandbox=AsyncMock(return_value=SimpleNamespace(id="sb-100")),
    )
    await mounts_mod.create_sandbox_with_storage(
        recover_backend, spec, reason="conversation", user_id="u-1",
    )
    assert len(sink.events) == 1

    # Inventory-listed create emits after quota mark_created.
    monkeypatch.setattr(sandbox_quota, "box_charge", lambda _b, _l: SimpleNamespace(metadata=lambda: {}))
    monkeypatch.setattr(sandbox_quota, "reserve", AsyncMock(return_value="k-1"))
    monkeypatch.setattr(sandbox_quota, "mark_created", AsyncMock())
    listed_backend = SimpleNamespace(
        name="fake_backend",
        supports_correlated_create=False,
        supports_inventory_listing=True,
        create_sandbox=AsyncMock(return_value=SimpleNamespace(id="sb-200")),
    )
    await mounts_mod.create_sandbox_with_storage(
        listed_backend, _make_spec(assignment_id="assign-2"), reason="conversation", user_id="u-2",
    )
    assert len(sink.events) == 2
    assert sink.events[1].sandbox_id == "sb-200"
    assert sink.events[1].user_id == "u-2"


@pytest.mark.asyncio
async def test_runtime_manager_sandbox_slice_heartbeat_destroy_and_watcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink = _RecordingSink()
    register_usage_metering_sink(sink)

    mgr = RemoteAgentRuntimeManager(sessions_repo=SimpleNamespace())  # type: ignore[arg-type]
    t0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(seconds=90)
    t2 = t1 + timedelta(seconds=30)

    # First heartbeat for an untracked box seeds the cursor without fabricating time.
    assert await mgr.emit_sandbox_runtime_slice("sb-untracked", now=t0) is False
    assert sink.events == []

    # Second heartbeat emits the exact elapsed slice.
    assert await mgr.emit_sandbox_runtime_slice(
        "sb-untracked",
        user_id="u-1",
        org_id="org-1",
        session_id="sess-1",
        agent_id="agt-1",
        backend="open_sandbox",
        now=t1,
    ) is True
    assert len(sink.events) == 1
    hb = sink.events[0]
    assert hb.kind == USAGE_KIND_SANDBOX_RUNTIME_SECONDS
    assert hb.quantity == 90.0
    assert hb.metadata["phase"] == "heartbeat"
    assert hb.metadata["slice_start"] == t0.isoformat()
    assert hb.metadata["slice_end"] == t1.isoformat()

    # Tracked box destroyed twice emits the same deterministic event_id.
    mgr.track_sandbox_metering(
        "sb-live",
        user_id="u-1",
        org_id="org-1",
        agent_id="agt-1",
        session_id="sess-1",
        backend="open_sandbox",
        now=t1,
    )
    assert await mgr.emit_sandbox_runtime_slice("sb-live", phase="destroyed", outcome="CONFIRMED", now=t2) is True
    assert await mgr.emit_sandbox_runtime_slice("sb-live", phase="destroyed", outcome="CONFIRMED", now=t2) is True
    assert sink.events[-2].quantity == 30.0
    assert sink.events[-2].event_id == sink.events[-1].event_id
    assert sink.events[-2].event_id == build_usage_event_id(
        USAGE_KIND_SANDBOX_RUNTIME_SECONDS, "sandbox_destroyed", "sb-live",
    )

    # destroy_sandbox_by_id emits only on CONFIRMED destruction.
    from astrabox.core.service.orchestrator import runtime_manager as rm_mod

    mgr.track_sandbox_metering("sb-refused", user_id="u-1", session_id="sess-1", backend="fake", now=t0)
    mgr.track_sandbox_metering("sb-confirmed", user_id="u-1", session_id="sess-1", backend="fake", now=t0)
    monkeypatch.setattr(mgr, "_resolve_sandbox_backend", AsyncMock(return_value="fake"))
    fake_provider = SimpleNamespace(
        confirm_destroyed=AsyncMock(
            side_effect=[
                SandboxDestruction.refused("sb-refused", detail="still held"),
                SandboxDestruction.confirmed_gone("sb-confirmed", detail="deleted"),
            ]
        ),
        renew=AsyncMock(return_value=t2),
    )
    monkeypatch.setattr(rm_mod, "sandbox_for_name", lambda _name: fake_provider)

    before = len(sink.events)
    assert (await mgr.destroy_sandbox_by_id("sb-refused")).confirmed is False
    assert len(sink.events) == before

    assert (await mgr.destroy_sandbox_by_id("sb-confirmed")).confirmed is True
    assert len(sink.events) == before + 1
    assert sink.events[-1].sandbox_id == "sb-confirmed"
    assert sink.events[-1].metadata["phase"] == "destroyed"

    # renew_sandbox_by_id emits a heartbeat slice for a tracked box.
    mgr.track_sandbox_metering("sb-renew", user_id="u-1", session_id="sess-1", backend="fake", now=t0)
    assert await mgr.renew_sandbox_by_id("sb-renew", 600) == t2
    assert sink.events[-1].sandbox_id == "sb-renew"
    assert sink.events[-1].metadata["phase"] == "heartbeat"
    assert sink.events[-1].quantity > 0.0

    # ExpirationWatcher emits live runtime slices only when metering is enabled.
    watcher = ExpirationWatcher(platform_service=SimpleNamespace(_runtime_manager=mgr))
    mgr._runtimes["sess-w"] = SimpleNamespace(sandbox_id="sb-w", user_id="u-w", session_id="sess-w")  # type: ignore[assignment]
    mgr.track_sandbox_metering("sb-w", user_id="u-w", session_id="sess-w", now=t0)
    summary = await watcher._emit_live_sandbox_usage()
    assert summary == {"sandbox_usage_events_emitted": 1}
    assert sink.events[-1].sandbox_id == "sb-w"

    reset_usage_metering_sink()
    assert await watcher._emit_live_sandbox_usage() == {}


@pytest.mark.asyncio
async def test_reader_hooks_turn_admission_and_llm_usage_emission() -> None:
    session_row = {
        "session_id": "sess-1",
        "user_id": "u-1",
        "org_id": "org-1",
        "agent_id": "agt-1",
        "model_name": "claude-sonnet-4-5",
        "sandbox_id": "sb-1",
        "engine_session_key": "eng-1",
    }
    connected = ConnectedRuntime(
        client=SimpleNamespace(engine_session_key="eng-1"),  # type: ignore[arg-type]
        sandbox_id="sb-1",
        sandbox_handle=None,
        runtime_identity={},
        engine_kind="claude_code",
        session=session_row,
    )
    sessions = SimpleNamespace(
        get_session=AsyncMock(side_effect=AssertionError("cached session should be reused")),
        compare_and_update_session=AsyncMock(),
    )
    deliver_attachments = AsyncMock(side_effect=lambda _s, item: item)
    committed = AsyncMock()

    async def _noop(*_args: Any) -> None:
        return None

    hooks = reader_hooks(
        sessions=sessions,  # type: ignore[arg-type]
        runtime_manager=None,
        realign_live_sandbox_owners=_noop,
        committed=committed,
        deliver_attachments=deliver_attachments,
    )("sess-1", connected)

    # Pre-turn admission denial stops attachment delivery and preserves retry hint.
    register_admission_controller(_TurnDenyingController("turn quota exhausted", retry_after_seconds=12.5))
    with pytest.raises(InputPreparationRefused) as exc_info:
        await hooks.prepare(RuntimeInput(input_id="in-1", content="hello"))
    assert exc_info.value.failure["code"] == "ADMISSION_DENIED"
    assert exc_info.value.failure["status_code"] == 429
    assert exc_info.value.failure["message"] == "turn quota exhausted"
    assert exc_info.value.failure["data"] == {
        "admission_kind": ADMISSION_KIND_TURN,
        "retry_after_seconds": 12.5,
    }
    assert deliver_attachments.await_count == 0

    # Noop sink emits nothing on ResponseEnd commit.
    batch = FactBatch(
        facts=[
            ResponseEnd(
                response_id="resp-1",
                outcome="completed",
                native_reason="end_turn",
                usage={
                    "input_tokens": 120,
                    "output_tokens": 80,
                    "cache_read_input_tokens": 40,
                    "total_cost_usd": 0.012,
                },
            ),
            ResponseEnd(response_id="resp-2", outcome="failed", native_reason="error", usage=None),
        ]
    )
    await hooks.committed(batch)
    assert committed.await_count == 1

    # Active sink emits deterministic llm_usage events for each ResponseEnd.
    sink = _RecordingSink()
    register_usage_metering_sink(sink)
    await hooks.committed(batch)
    assert len(sink.events) == 2

    ev1, ev2 = sink.events
    assert ev1.kind == USAGE_KIND_LLM_USAGE
    assert ev1.quantity == 240.0
    assert ev1.unit == "tokens"
    assert ev1.user_id == "u-1"
    assert ev1.org_id == "org-1"
    assert ev1.session_id == "sess-1"
    assert ev1.sandbox_id == "sb-1"
    assert ev1.agent_id == "agt-1"
    assert ev1.metadata["response_id"] == "resp-1"
    assert ev1.metadata["engine_kind"] == "claude_code"
    assert ev1.metadata["model_name"] == "claude-sonnet-4-5"
    assert ev1.metadata["usage_reported"] is True
    assert ev1.metadata["total_cost_usd"] == 0.012
    assert ev1.event_id == build_usage_event_id(USAGE_KIND_LLM_USAGE, "response_ended", "sess-1", "resp-1")

    assert ev2.quantity == 0.0
    assert ev2.metadata["usage_reported"] is False
    assert ev2.metadata["outcome"] == "failed"

    qty, meta = summarize_llm_usage(
        {
            "total_tokens": 500,
            "input_tokens": 100,
            "output_tokens": True,
            "reasoning_tokens": -5,
            "cache_creation_input_tokens": float("nan"),
        }
    )
    assert qty == 500.0
    assert meta["usage_reported"] is True
    assert meta["input_tokens"] == 100
    assert "output_tokens" not in meta
    assert "reasoning_tokens" not in meta
    assert "cache_creation_input_tokens" not in meta


def test_load_entry_point_providers_registers_usage_metering_sink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import astrabox.providers as providers_mod

    class _PluginSink:
        async def emit(self, event: UsageEvent) -> None:
            return None

    class _BadPlugin:
        pass

    good_ep = SimpleNamespace(
        name="test_sink",
        value="mod:Sink",
        group=USAGE_METERING_GROUP,
        load=lambda: _PluginSink,
    )
    monkeypatch.setattr(
        providers_mod,
        "_select_entry_points",
        lambda group: {"test_sink": good_ep} if group == USAGE_METERING_GROUP else {},
    )
    load_entry_point_providers()
    assert isinstance(get_usage_metering_sink(), _PluginSink)

    reset_usage_metering_sink()
    bad_ep = SimpleNamespace(
        name="bad_sink",
        value="mod:Bad",
        group=USAGE_METERING_GROUP,
        load=lambda: _BadPlugin,
    )
    monkeypatch.setattr(
        providers_mod,
        "_select_entry_points",
        lambda group: {"bad_sink": bad_ep} if group == USAGE_METERING_GROUP else {},
    )
    with pytest.raises(RuntimeError, match="UsageMeteringSink"):
        load_entry_point_providers()
