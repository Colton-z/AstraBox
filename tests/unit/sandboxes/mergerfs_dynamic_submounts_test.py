"""Dynamic root and per-conversation submount contract for mergerfs workspace routing."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from astrabox.providers.open_sandbox.workspace_route import mergerfs_node
from astrabox.providers.open_sandbox.workspace_route._mergerfs_docker import DockerMounts
from astrabox.providers.open_sandbox.workspace_route._mergerfs_kubernetes import KubernetesMounts
from astrabox.providers.open_sandbox.workspace_route.mergerfs import (
    MANAGED,
    MergerfsWorkspaceRouter,
    MountAssignment,
    verify_status,
)
from astrabox.seams.storage import (
    WORKSPACE_ASSIGNMENT_METADATA_KEY,
    StorageMountPlan,
    dynamic_root_leaf,
    is_dynamic_root_subpath,
)


def _fake_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "astrabox.providers.open_sandbox.workspace_route.mergerfs.load_astrabox_settings",
        lambda: SimpleNamespace(
            workspace_mount_root="/var/lib/astrabox/views",
            workspace_mounter_image="ghcr.io/astrabox/workspace-mounter:test",
            workspace_storage_topology="local",
        ),
    )


def test_dynamic_root_helpers_validate_single_leaf() -> None:
    assert is_dynamic_root_subpath("@dynamic/conversations") is True
    assert is_dynamic_root_subpath("workspaces/abc/workspace") is False
    assert dynamic_root_leaf("@dynamic/conversations") == "conversations"

    for invalid in (
        "@dynamic/",
        "@dynamic/.",
        "@dynamic/..",
        "@dynamic/.mergerfs",
        "@dynamic/a/b",
        "workspaces/abc",
    ):
        with pytest.raises(ValueError):
            dynamic_root_leaf(invalid)


def test_mount_assignment_accepts_dynamic_root_and_rejects_traversal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_settings(monkeypatch)
    assignment = MountAssignment.configured(
        "assign-1",
        StorageMountPlan("vol-1", (("/home/conversations", "@dynamic/conversations"),)),
    )
    assert assignment.mounts == (("/home/conversations", "@dynamic/conversations"),)
    serve_cmd = assignment.command("serve")
    assert "--assignment" in serve_cmd
    assert "assign-1" in serve_cmd

    verify_status(
        json.dumps(
            {
                "state": "READY",
                "binding": None,
                "version": mergerfs_node.VERSION,
                "mounts": [
                    {
                        "box_path": "/home/conversations",
                        "storage_subpath": "@dynamic/conversations",
                        "consumer_subpath": "0/conversations",
                        "passthrough_io": "rw",
                        "cache_files": "auto-full",
                        "dynamic": True,
                        "submounts": {},
                    }
                ],
            }
        ),
        assignment,
    )

    with pytest.raises(ValueError):
        MountAssignment.configured(
            "assign-1",
            StorageMountPlan("vol-1", (("/home/conversations", "@dynamic/../escape"),)),
        )
    with pytest.raises(ValueError):
        MountAssignment.configured(
            "assign-1",
            StorageMountPlan("vol-1", (("/home/conversations", "@dynamic/.mergerfs"),)),
        )


async def test_router_provision_exports_dynamic_leaf(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_settings(monkeypatch)
    router = MergerfsWorkspaceRouter()
    captured: list[MountAssignment] = []

    class _Driver:
        def __enter__(self) -> _Driver:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def provision(self, assignment: MountAssignment, receipt: dict[str, str]) -> None:
            captured.append(assignment)

    monkeypatch.setattr(router, "_driver", lambda: _Driver())
    monkeypatch.setattr(
        "astrabox.providers.open_sandbox.workspace_route.mergerfs.sandbox_installation_id",
        lambda: _coro("inst-1"),
    )

    plan = await router.provision_mounts(
        "assign-dyn",
        StorageMountPlan("vol-1", (("/home/conversations", "@dynamic/conversations"),)),
        sandbox_backend="open_sandbox",
    )
    assert plan.mounts == (("/home/conversations", "0/conversations"),)
    assert captured[0].mounts == (("/home/conversations", "@dynamic/conversations"),)


async def _coro(value: Any) -> Any:
    return value


def test_kubernetes_pod_mounts_ephemeral_staging(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_settings(monkeypatch)
    assignment = MountAssignment.configured(
        "assign-k8s",
        StorageMountPlan("pvc-data", (("/home/conversations", "@dynamic/conversations"),)),
    )
    driver = object.__new__(KubernetesMounts)
    pod = driver._pod(
        assignment,
        {
            "astrabox.storage-id": "assign-k8s",
            "astrabox.sandbox-backend": "open_sandbox",
            "astrabox.installation": "inst-1",
        },
    )
    container = pod["spec"]["containers"][0]
    assert {"name": "staging", "mountPath": "/staging"} in container["volumeMounts"]
    assert {"name": "staging", "emptyDir": {}} in pod["spec"]["volumes"]


async def test_router_mount_and_unmount_delegate_to_driver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = MergerfsWorkspaceRouter()
    calls: list[tuple[str, Any]] = []

    class _Driver:
        def __enter__(self) -> _Driver:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def mount_subpath(
            self,
            assignment_id: str,
            leaf: str,
            relative_path: str,
            backing_subpath: str,
            *,
            uid: int | None = None,
            gid: int | None = None,
        ) -> str:
            calls.append(("mount", (assignment_id, leaf, relative_path, backing_subpath, uid, gid)))
            return json.dumps({"state": "MOUNTED"})

        def unmount_subpath(self, assignment_id: str, leaf: str, relative_path: str) -> str:
            calls.append(("unmount", (assignment_id, leaf, relative_path)))
            return json.dumps({"state": "UNMOUNTED"})

    monkeypatch.setattr(router, "_driver", lambda: _Driver())

    await router.mount_subpath(
        "assign-1",
        box_root="/home/conversations",
        relative_path="conv_abc/workspace",
        backing=StorageMountPlan(
            "vol-1", (("/home/conversations/conv_abc/workspace", "astrabox/workspaces/w1/workspace"),)
        ),
        uid=2001,
        gid=2001,
    )
    await router.unmount_subpath(
        "assign-1",
        box_root="/home/conversations",
        relative_path="conv_abc/workspace",
    )

    assert calls == [
        ("mount", ("assign-1", "conversations", "conv_abc/workspace", "astrabox/workspaces/w1/workspace", 2001, 2001)),
        ("unmount", ("assign-1", "conversations", "conv_abc/workspace")),
    ]


def test_docker_unmount_missing_helper_is_idempotent() -> None:
    driver = object.__new__(DockerMounts)
    driver.client = SimpleNamespace(containers=MagicMock())
    driver._get = lambda _collection, _name: None  # type: ignore[method-assign]
    assert driver.unmount_subpath("assign-missing", "conversations", "conv_1/workspace") == ""


def test_k8s_unmount_missing_pod_is_idempotent() -> None:
    driver = object.__new__(KubernetesMounts)
    driver.api = SimpleNamespace(read_namespaced_pod=MagicMock())
    driver._read = lambda _fn, _name: None  # type: ignore[method-assign]
    assert driver.unmount_subpath("assign-missing", "conversations", "conv_1/workspace") == ""


def _setup_dynamic_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, assignment: str = "assign-1"
) -> tuple[Path, Path, Path, set[str]]:
    root = tmp_path / "views"
    data = tmp_path / "data"
    staging = tmp_path / "staging"
    root.mkdir()
    data.mkdir()
    staging.mkdir()
    monkeypatch.setattr(mergerfs_node, "STAGING_ROOT", staging)

    control = root / ".control"
    control.mkdir(mode=0o700)
    os.chmod(control, 0o700)
    monkeypatch.setattr(mergerfs_node, "_control", lambda _root: control)

    state = {
        "data": str(data),
        "initial_mounts": [["/home/conversations", "@dynamic/conversations"]],
        "mounts": [["/home/conversations", "@dynamic/conversations"]],
        "binding": None,
        "shared": False,
        "phase": "READY",
        "assignment": assignment,
        "submounts": {},
    }
    mergerfs_node._save(control, state)
    mounted: set[str] = set()
    monkeypatch.setattr(mergerfs_node, "_mountinfo_targets", lambda: set(mounted))
    return root, data, staging, mounted


def test_node_mount_subpath_idempotent_ownership_and_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, data, staging, mounted = _setup_dynamic_state(tmp_path, monkeypatch)
    commands: list[tuple[str, ...]] = []
    chown_calls: list[tuple[str, int, int]] = []

    def fake_run(*args: str) -> str:
        commands.append(args)
        if args[:2] == ("mount", "--bind"):
            mounted.add(args[3])
        elif args[0] == "umount":
            mounted.discard(args[1])
        return ""

    monkeypatch.setattr(mergerfs_node, "_run", fake_run)
    monkeypatch.setattr(
        mergerfs_node.os,
        "chown",
        lambda path, uid, gid: chown_calls.append((str(path), uid, gid)),
    )
    monkeypatch.setattr(
        mergerfs_node.os,
        "chmod",
        lambda path, mode: None,
    )

    first = mergerfs_node._mount_subpath(
        root, data, "assign-1", "conversations", "conv_1/workspace", "workspaces/w1/workspace", uid=2001, gid=2001
    )
    assert first["state"] == "MOUNTED"
    expected_source = str(data / "workspaces/w1/workspace")
    expected_target = str(staging / "0/conversations/conv_1/workspace")
    assert commands == [("mount", "--bind", expected_source, expected_target)]
    assert chown_calls == [(expected_source, 2001, 2001)]

    # Idempotent replay on identical backing does not remount or chown again.
    second = mergerfs_node._mount_subpath(
        root, data, "assign-1", "conversations", "conv_1/workspace", "workspaces/w1/workspace", uid=2001, gid=2001
    )
    assert second["idempotent"] is True
    assert len(commands) == 1
    assert len(chown_calls) == 1

    # Existing non-empty directory is never chowned.
    existing_dir = data / "workspaces/w2/workspace"
    existing_dir.mkdir(parents=True)
    (existing_dir / "keep.txt").write_text("data", encoding="utf-8")
    chown_calls.clear()
    mergerfs_node._mount_subpath(
        root, data, "assign-1", "conversations", "conv_2/workspace", "workspaces/w2/workspace", uid=2002, gid=2002
    )
    assert chown_calls == []

    # Conflicting backing for same relative path fails closed.
    with pytest.raises(RuntimeError, match="different backing path"):
        mergerfs_node._mount_subpath(
            root, data, "assign-1", "conversations", "conv_1/workspace", "workspaces/other/workspace", uid=2001, gid=2001
        )

    # Path traversal and .mergerfs fail closed.
    with pytest.raises(ValueError):
        mergerfs_node._mount_subpath(
            root, data, "assign-1", "conversations", "../escape", "workspaces/w3/workspace"
        )
    with pytest.raises(ValueError):
        mergerfs_node._mount_subpath(
            root, data, "assign-1", "conversations", ".mergerfs/workspace", "workspaces/w3/workspace"
        )

    # Unmount cleans mount and state, and repeated unmount is idempotent.
    unmounted = mergerfs_node._unmount_subpath(root, "assign-1", "conversations", "conv_1/workspace")
    assert unmounted["state"] == "UNMOUNTED"
    assert ("umount", expected_target) in commands
    assert expected_target not in mounted
    saved = mergerfs_node._load(root / ".control")
    assert "conv_1/workspace" not in saved["submounts"]["0"]
    mergerfs_node._unmount_subpath(root, "assign-1", "conversations", "conv_1/workspace")


def test_node_mount_subpath_rejects_static_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "views"
    data = tmp_path / "data"
    root.mkdir()
    data.mkdir()
    control = root / ".control"
    control.mkdir(mode=0o700)
    os.chmod(control, 0o700)
    monkeypatch.setattr(mergerfs_node, "_control", lambda _root: control)
    mergerfs_node._save(
        control,
        {
            "data": str(data),
            "initial_mounts": [["/home/conversations", "workspaces/agent-1"]],
            "mounts": [["/home/conversations", "workspaces/agent-1"]],
            "binding": None,
            "shared": False,
            "phase": "READY",
        },
    )
    with pytest.raises(RuntimeError, match="No dynamic workspace view"):
        mergerfs_node._mount_subpath(
            root, data, "assign-1", "conversations", "conv_1/workspace", "workspaces/w1/workspace"
        )


def test_node_serve_shutdown_unmounts_views_before_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "views"
    data = tmp_path / "data"
    staging = tmp_path / "staging"
    data.mkdir()
    staging.mkdir()
    monkeypatch.setattr(mergerfs_node, "STAGING_ROOT", staging)
    monkeypatch.setattr(mergerfs_node, "_preflight", lambda _data, _shared: None)
    monkeypatch.setattr(mergerfs_node.os, "geteuid", lambda: 0)
    monkeypatch.setattr(mergerfs_node, "_read_view", lambda *_args, **_kwargs: {"ok": True})
    monkeypatch.setattr(mergerfs_node, "_status", lambda *_args, **_kwargs: {"state": "READY"})

    control_dir = root / ".control"
    monkeypatch.setattr(
        mergerfs_node,
        "_control",
        lambda _root: (control_dir.mkdir(parents=True, exist_ok=True), os.chmod(control_dir, 0o700), control_dir)[2],
    )
    monkeypatch.setattr(mergerfs_node, "_lock", lambda *_args, **_kwargs: _noop_ctx())
    monkeypatch.setattr(
        mergerfs_node,
        "_mountinfo_targets",
        lambda: {
            f"{staging}/0/conversations/conv_1/workspace",
            f"{staging}/0/conversations/conv_1/workspace/nested",
        },
    )
    view_mounted = {"active": False}

    def fake_mounted(view: Path) -> dict[str, Any] | None:
        if view_mounted["active"]:
            return {"target": str(view), "source": mergerfs_node._source(root, int(view.name)), "fstype": "fuse.mergerfs"}
        return None

    class _Proc:
        def __init__(self, _cmd: list[str]) -> None:
            view_mounted["active"] = True
            self.returncode = 0

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            return None

        def wait(self, timeout: int = 5) -> int:
            return 0

    unmounts: list[str] = []

    def fake_run(*args: str) -> str:
        assert args[0] == "umount"
        unmounts.append(args[1])
        return ""

    monkeypatch.setattr(mergerfs_node, "_mounted", fake_mounted)
    monkeypatch.setattr(mergerfs_node.subprocess, "Popen", _Proc)
    monkeypatch.setattr(mergerfs_node, "_run", fake_run)

    import threading

    orig_event = threading.Event

    class _StopImmediately(orig_event):
        def wait(self, timeout: float | None = None) -> bool:
            return True

    monkeypatch.setattr(mergerfs_node.threading, "Event", _StopImmediately)
    # Trigger clean exit from loop immediately after startup.
    assert stat.S_IMODE(control_dir.stat().st_mode if control_dir.exists() else 0o700) == 0o700
    mergerfs_node._serve(
        root,
        data,
        [["/home/conversations", "@dynamic/conversations"]],
        False,
        assignment="assign-stop",
    )

    assert unmounts == [
        str(root / "0"),
        f"{staging}/0/conversations/conv_1/workspace/nested",
        f"{staging}/0/conversations/conv_1/workspace",
    ]


class _noop_ctx:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: Any) -> None:
        return None


def test_docker_helper_label_verification_uses_assignment_digest() -> None:
    import hashlib

    assignment_id = "assign-check"
    digest = hashlib.sha256(assignment_id.encode()).hexdigest()
    name = "astrabox-view-" + digest[:32]
    container = SimpleNamespace(
        name=name,
        status="running",
        labels={MANAGED: "mergerfs", WORKSPACE_ASSIGNMENT_METADATA_KEY: digest[:63]},
        attrs={"RestartCount": 0},
        reload=lambda: None,
    )
    driver = object.__new__(DockerMounts)
    driver.client = SimpleNamespace(containers=MagicMock())
    driver._get = lambda _c, requested: container if requested == name else None  # type: ignore[method-assign]
    assert driver._helper_by_assignment(assignment_id) is container
