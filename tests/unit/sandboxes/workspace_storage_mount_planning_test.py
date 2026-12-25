"""Each conversation and each workspace has a durable directory of its own.

The planner keys a conversation's files by its session, not by the account it
runs as — that account is the same in every box — and two workspaces never
share a directory.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from astrabox.core.service.orchestrator.runtime.storage import (
    plan_subject_storage_mounts,
)
from astrabox.providers import register_builtin_providers

# Planning reads each engine's profile; register the built-ins here instead of
# relying on an earlier test file having done it.
register_builtin_providers()

#: The platform's name for the workspace under test. Opaque on purpose: the
#: layout must not spell an Agent, an Assistant or a Session anywhere.
_WORKSPACE = "0f9c2b7a4e114d0c9e1a3b5d7f9a1c3e"


def _settings(base: str = "/astrabox") -> Any:
    return SimpleNamespace(nas_base_path=base)


def _identity(**overrides: Any) -> dict[str, Any]:
    identity = {
        "sandbox_tenancy": "agent",
        "linux_user": "agent",
        "home_dir": "/home/agent",
        "workspace_dir": "/home/agent/workspace",
        "workspace_source_dir": "/home/agent/conversations/session-1",
        "session_id": "session-1",
    }
    identity.update(overrides)
    return identity


def test_a_conversation_is_keyed_by_its_session_not_by_its_account() -> None:
    """The exact defect that took the planner out of the tree.

    The original keyed this path by `identity["linux_user"]`. `27dd68d0` moved
    the workload account into the image, which made that name the same in every
    box — so two conversations of one Agent would have been handed the same
    durable directory. The session id is what actually differs.
    """

    planned = plan_subject_storage_mounts(
        subject_kind="deployment_conversation",
        workspace_id=_WORKSPACE,
        settings=_settings(),
        agent_id="agent-7",
        runtime_identity=_identity(),
    )

    assert planned == [
        (
            "/home/agent/conversations/session-1",
            f"/astrabox/workspaces/{_WORKSPACE}/workspace",
        )
    ]
    assert "agent" not in planned[0][1].rsplit("/", 1)[1], (
        "the durable path must not be keyed by the account name"
    )


def test_two_workspaces_do_not_share_a_directory() -> None:
    """The workspace id is what separates them, and the only thing that does."""

    first, second = (
        plan_subject_storage_mounts(
            subject_kind="deployment_conversation",
            workspace_id=workspace,
            settings=_settings(),
            agent_id="agent-7",
            runtime_identity=_identity(
                session_id="session-1",
                workspace_source_dir="/home/agent/conversations/session-1",
            ),
        )[0]
        for workspace in (_WORKSPACE, "b41d9f5c8a2e4677b0d3c9e2f4a6b8d0")
    )

    assert first[1] != second[1]


async def test_dynamic_runtime_root_skips_agent_workspace_id(
    monkeypatch: Any,
) -> None:
    from astrabox.core.service.orchestrator.engine.provisioning import plan_workspace_mounts
    from astrabox.core.service.orchestrator.runtime.storage import _identity

    async def _forbid_ensure(**_kwargs: Any) -> str:
        raise AssertionError("dynamic runtime root must not mint agents.workspace_id")

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.ensure_workspace_id",
        _forbid_ensure,
    )
    monkeypatch.setattr(_identity, "ensure_workspace_id", _forbid_ensure)
    monkeypatch.setattr(
        "astrabox.common.utils.settings.load_astrabox_settings",
        lambda: SimpleNamespace(sandbox_workspace_volume="nas-vol", nas_base_path="/astrabox"),
    )

    planned = await plan_workspace_mounts(
        subject_kind="deployment_runtime",
        session_id="",
        agent_id="agent-7",
        assistant_id=None,
        user_id=None,
        runtime_identity=None,
        dynamic_submounts=True,
    )
    assert planned == (("/home/conversations", "@dynamic/conversations"),)


async def test_static_runtime_root_keeps_agent_workspace_id(
    monkeypatch: Any,
) -> None:
    from astrabox.core.service.orchestrator.engine.provisioning import plan_workspace_mounts
    from astrabox.core.service.orchestrator.runtime.storage import _identity

    async def _agent_wid(**kwargs: Any) -> str:
        assert kwargs["subject_kind"] == "deployment_runtime"
        return "agent-ws-1"

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.ensure_workspace_id",
        _agent_wid,
    )
    monkeypatch.setattr(_identity, "ensure_workspace_id", _agent_wid)
    monkeypatch.setattr(
        "astrabox.common.utils.settings.load_astrabox_settings",
        lambda: SimpleNamespace(sandbox_workspace_volume="nas-vol", nas_base_path="/astrabox"),
    )

    planned = await plan_workspace_mounts(
        subject_kind="deployment_runtime",
        session_id="",
        agent_id="agent-7",
        assistant_id=None,
        user_id=None,
        runtime_identity=None,
        dynamic_submounts=False,
    )
    assert planned == (("/home/conversations", "/astrabox/workspaces/agent-ws-1"),)


async def test_plan_shared_conversation_submount_new_returning_and_legacy(
    monkeypatch: Any,
) -> None:
    from astrabox.core.service.orchestrator.runtime.storage import (
        _identity,
        plan_shared_conversation_submount,
    )

    settings = SimpleNamespace(sandbox_workspace_volume="nas-vol", nas_base_path="/astrabox")
    identity = {
        "home_dir": "/home/conversations/conv_abc",
        "workspace_source_dir": "/home/conversations/conv_abc/workspace",
        "linux_user": "conv_abc",
    }

    minted_calls: list[str] = []

    async def _mint_session_wid(*, subject_kind: str, session_id: str | None = None, **_kw: Any) -> str:
        assert subject_kind == "deployment_conversation"
        minted_calls.append(str(session_id))
        return "conv-ws-new"

    monkeypatch.setattr(_identity, "ensure_workspace_id", _mint_session_wid)

    # New shared conversation mints its own sessions.workspace_id.
    new_plan = await plan_shared_conversation_submount(
        session_id="sess-new",
        agent_id="agent-7",
        runtime_identity=identity,
        settings=settings,
        persisted_session={},
    )
    assert new_plan == (
        "/home/conversations",
        "conv_abc/workspace",
        "/astrabox/workspaces/conv-ws-new/workspace",
    )
    assert minted_calls == ["sess-new"]

    # Returning new-format session reuses its sessions.workspace_id.
    returning_plan = await plan_shared_conversation_submount(
        session_id="sess-ret",
        agent_id="agent-7",
        runtime_identity=identity,
        settings=settings,
        persisted_session={"workspace_id": "conv-ws-existing", "runtime_identity": identity},
    )
    assert returning_plan == (
        "/home/conversations",
        "conv_abc/workspace",
        "/astrabox/workspaces/conv-ws-existing/workspace",
    )
    assert minted_calls == ["sess-new"]

    # Legacy shared session (no sessions.workspace_id, persisted linux_user, agent has workspace_id).
    class _FakeAgentRepo:
        async def get_agent(self, agent_id: str) -> dict[str, Any]:
            assert agent_id == "agent-7"
            return {"workspace_id": "agent-legacy-ws"}

    monkeypatch.setattr(
        "astrabox.persistence.repository.agent_repository.AgentRepository",
        _FakeAgentRepo,
    )
    legacy_plan = await plan_shared_conversation_submount(
        session_id="sess-legacy",
        agent_id="agent-7",
        runtime_identity=identity,
        settings=settings,
        persisted_session={"runtime_identity": {"linux_user": "conv_abc"}},
    )
    assert legacy_plan == (
        "/home/conversations",
        "conv_abc/workspace",
        "/astrabox/workspaces/agent-legacy-ws/conv_abc/workspace",
    )
    assert minted_calls == ["sess-new"]


async def test_attach_and_detach_respect_dynamic_metadata(
    monkeypatch: Any,
) -> None:
    from astrabox.core.service.orchestrator.runtime.storage.mounts import (
        attach_shared_conversation_workspace,
        detach_shared_conversation_workspace,
    )
    from astrabox.seams.storage import (
        WORKSPACE_ASSIGNMENT_METADATA_KEY,
        WORKSPACE_DYNAMIC_SUBMOUNTS_METADATA_KEY,
        StorageMountPlan,
    )

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.mounts.load_astrabox_settings",
        lambda: SimpleNamespace(sandbox_workspace_volume="nas-vol", nas_base_path="/astrabox"),
    )

    calls: list[tuple[str, Any]] = []

    class _Route:
        supports_dynamic_submounts = True

        async def mount_subpath(self, assignment_id: str, **kwargs: Any) -> None:
            calls.append(("mount", assignment_id, kwargs))

        async def unmount_subpath(self, assignment_id: str, **kwargs: Any) -> None:
            calls.append(("unmount", assignment_id, kwargs))

    class _Backend:
        name = "open_sandbox"

        def __init__(self, metadata: dict[str, str]) -> None:
            self._metadata = metadata
            self._route = _Route()

        def workspace_route(self) -> Any:
            return self._route

        async def describe_sandbox(self, _sandbox_id: str) -> Any:
            return SimpleNamespace(metadata=self._metadata)

    class _Storage:
        async def provision_mounts(self, _assignment: str, mounts: tuple[tuple[str, str], ...]) -> StorageMountPlan:
            return StorageMountPlan("nas-vol", mounts)

    monkeypatch.setattr(
        "astrabox.core.service.orchestrator.runtime.storage.mounts.storage_provider",
        lambda: _Storage(),
    )

    identity = {
        "home_dir": "/home/conversations/conv_abc",
        "workspace_source_dir": "/home/conversations/conv_abc/workspace",
        "linux_user": "conv_abc",
    }

    # Pre-upgrade static shared box is skipped cleanly.
    static_backend = _Backend({WORKSPACE_ASSIGNMENT_METADATA_KEY: "assign-old"})
    assert (
        await attach_shared_conversation_workspace(
            backend=static_backend,
            sandbox_id="sb-old",
            session_id="sess-1",
            agent_id="agent-1",
            runtime_identity=identity,
            workspace_id="ws-1",
        )
        is False
    )
    assert (
        await detach_shared_conversation_workspace(
            backend=static_backend,
            sandbox_id="sb-old",
            runtime_identity=identity,
        )
        is False
    )
    assert calls == []

    # Dynamic shared box mounts and unmounts the conversation submount.
    dyn_backend = _Backend(
        {
            WORKSPACE_ASSIGNMENT_METADATA_KEY: "assign-dyn",
            WORKSPACE_DYNAMIC_SUBMOUNTS_METADATA_KEY: "true",
        }
    )
    assert (
        await attach_shared_conversation_workspace(
            backend=dyn_backend,
            sandbox_id="sb-dyn",
            session_id="sess-1",
            agent_id="agent-1",
            runtime_identity=identity,
            workspace_id="ws-1",
            uid=2001,
            gid=2001,
        )
        is True
    )
    assert (
        await detach_shared_conversation_workspace(
            backend=dyn_backend,
            sandbox_id="sb-dyn",
            runtime_identity=identity,
        )
        is True
    )
    assert len(calls) == 2
    assert calls[0][0] == "mount" and calls[0][1] == "assign-dyn"
    assert calls[0][2]["relative_path"] == "conv_abc/workspace"
    assert calls[0][2]["backing"].mounts == (
        ("/home/conversations/conv_abc/workspace", "/astrabox/workspaces/ws-1/workspace"),
    )
    assert calls[0][2]["uid"] == 2001 and calls[0][2]["gid"] == 2001
    assert calls[1] == (
        "unmount",
        "assign-dyn",
        {"box_root": "/home/conversations", "relative_path": "conv_abc/workspace"},
    )
