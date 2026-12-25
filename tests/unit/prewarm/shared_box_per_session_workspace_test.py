"""Shared-box dynamic submount ordering across lease, warm claim, and teardown."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from astrabox.core.service.orchestrator.runtime.shared_sandbox_lease import (
    SharedSandboxLease,
)


async def test_shared_lease_attaches_before_open_and_rolls_back_on_failure() -> None:
    events: list[str] = []

    class _Provider:
        name = "open_sandbox"

        async def read_listening_ports(self, _sandbox_id: str) -> set[int]:
            return set()

        async def prepare_isolated_workspace(
            self, _sandbox_id: str, *, workspace_dir: str, uid: int, gid: int
        ) -> None:
            events.append(f"prepare:{workspace_dir}:{uid}")

        async def open_isolated_session(self, _sandbox_id: str, **_kwargs: Any) -> Any:
            events.append("open")
            raise RuntimeError("boom")

        async def close_isolated_session(self, _sandbox_id: str, _child_id: str) -> None:
            events.append("close")

    class _AgentRepo:
        pass

    lease = SharedSandboxLease(agent_repo=_AgentRepo(), provider=_Provider())

    async def _before(sandbox_id: str, uid: int) -> None:
        events.append(f"attach:{sandbox_id}:{uid}")

    async def _failed(sandbox_id: str, uid: int) -> None:
        events.append(f"detach:{sandbox_id}:{uid}")

    with pytest.raises(RuntimeError, match="boom"):
        await lease.open_unclaimed_slot(
            agent_id="agent-1",
            sandbox_id="sb-1",
            home_dir="/home/conversations/conv_1",
            workspace_dir="/workspace",
            workspace_source_dir="/home/conversations/conv_1/workspace",
            requested_uid=2001,
            before_open_session=_before,
            on_open_session_failed=_failed,
        )

    assert events == [
        "prepare:/home/conversations/conv_1:2001",
        "attach:sb-1:2001",
        "prepare:/home/conversations/conv_1/workspace:2001",
        "prepare:/home/conversations/conv_1/tmp:2001",
        "open",
        "detach:sb-1:2001",
    ]


async def test_claim_prepared_engine_sandbox_skips_shared_slot_for_returning_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator.engine import provisioning

    monkeypatch.setattr(provisioning, "prepared_runtime_serves", lambda _t: True)
    monkeypatch.setattr(
        provisioning,
        "load_astrabox_settings",
        lambda: SimpleNamespace(sandbox_workspace_volume="nas-vol"),
    )

    called_claim = False

    async def _unexpected_claim(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal called_claim
        called_claim = True
        return None

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.agent.prepared_slots.claim_prepared_seat",
        _unexpected_claim,
    )

    result = await provisioning.claim_prepared_engine_sandbox(
        SimpleNamespace(),
        session_id="sess-returning",
        assignment_id="assign-1",
        template=SimpleNamespace(agent_id="agent-1", runtime_generation="gen-1"),
        workspace_plan=SimpleNamespace(resume_engine_session_key=""),
        user_id="u1",
        request=SimpleNamespace(),  # type: ignore[arg-type]
        backend_adapter=SimpleNamespace(name="open_sandbox"),
        credential="tok",
        mcp_vault_write=None,
        vault_enabled=False,
        session_log=None,
        session={"workspace_id": "ws-existing"},
    )
    assert result is None
    assert called_claim is False


async def test_release_persisted_placement_detaches_dynamic_submount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from astrabox.core.service.orchestrator.runtime_manager import RemoteAgentRuntimeManager

    events: list[str] = []
    identity = {
        "isolated_session_id": "iso-agent",
        "terminal_isolated_session_id": "iso-term",
        "home_dir": "/home/conversations/conv_1",
        "workspace_source_dir": "/home/conversations/conv_1/workspace",
    }

    class _FakeSessionRepo:
        async def get_session(self, _sid: str) -> dict[str, Any]:
            return {
                "sandbox_id": "sb-1",
                "sandbox_backend": "open_sandbox",
                "runtime_identity": identity,
            }

    class _FakeProvider:
        async def close_isolated_session(self, _sb: str, child_id: str) -> None:
            events.append(f"close:{child_id}")

    async def _fake_detach(**kwargs: Any) -> bool:
        events.append(f"detach:{kwargs['sandbox_id']}")
        return True

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime_manager.SessionRepository",
        _FakeSessionRepo,
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime_manager.sandbox_for_name",
        lambda _name: _FakeProvider(),
    )
    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.mounts.detach_shared_conversation_workspace",
        _fake_detach,
    )

    manager = object.__new__(RemoteAgentRuntimeManager)
    destruction = await manager._release_persisted_placement(
        session_id="sess-1",
        sandbox_id="sb-1",
    )
    assert destruction is not None
    assert events == ["close:iso-term", "close:iso-agent", "detach:sb-1"]
