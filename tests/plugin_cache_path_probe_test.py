"""Real ``bash -lc`` regression tests for plugin-cache path probing."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.runtime.storage import _plugin_cache as plugin_cache
from astrabox.seams.sandbox_data import SandboxCommandResult


class _RealBashCommands:
    """Execute ``commands.run`` through a real ``bash`` subprocess."""

    def __init__(self) -> None:
        self.commands: list[str] = []

    async def run(self, command: str, **_kwargs: Any) -> SandboxCommandResult:
        self.commands.append(command)
        proc = subprocess.run(command, shell=True, capture_output=True, text=True)
        return SandboxCommandResult(
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )


class _FakeUnderlyingSandbox:
    def __init__(self) -> None:
        self.commands = _RealBashCommands()


def _install_cache_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, existing_rel_paths: tuple[str, ...]
) -> Path:
    cache_dir = tmp_path / "plugin-cache"
    monkeypatch.setattr(plugin_cache, "AGENT_RUNTIME_PACKAGE_CACHE_DIR", str(cache_dir))
    monkeypatch.setattr(plugin_cache, "AGENT_RUNTIME_PACKAGE_CACHE_BASE_DIR", str(tmp_path))

    async def _fake_clone(
        _underlying: Any, *, target: str, **_kwargs: Any
    ) -> None:
        target_path = Path(target)
        (target_path / ".git").mkdir(parents=True, exist_ok=True)
        for rel in existing_rel_paths:
            (target_path / rel).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(plugin_cache, "_clone_git_repo_in_sandbox", _fake_clone)
    return cache_dir


@pytest.mark.asyncio
async def test_prepare_plugin_cache_rejects_missing_path_in_real_bash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing ``packages[].paths`` must abort the ``&&`` probe chain and raise ``PACKAGE_INVALID``."""
    cache_dir = _install_cache_env(
        monkeypatch, tmp_path, existing_rel_paths=("plugins/valid",)
    )
    underlying = _FakeUnderlyingSandbox()
    template = {
        "packages": [
            {
                "kind": "claude-plugin",
                "protocol": "https",
                "url": "https://example.com/team/plugins.git",
                "branch": "main",
                "paths": ["plugins/valid", "plugins/missing-plugin"],
            }
        ]
    }

    with pytest.raises(APIError) as exc_info:
        await plugin_cache.prepare_agent_runtime_plugin_cache(
            object(), template, get_underlying_sandbox_fn=lambda _sbx: underlying
        )

    assert exc_info.value.code == "PACKAGE_INVALID"
    assert "plugins/missing-plugin" in exc_info.value.message
    assert not (cache_dir / ".plugin-cache-hash").exists()


@pytest.mark.asyncio
async def test_prepare_plugin_cache_writes_hash_when_all_paths_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When every configured path exists on disk, finalize writes ``.plugin-cache-hash``."""
    cache_dir = _install_cache_env(
        monkeypatch,
        tmp_path,
        existing_rel_paths=("plugins/valid", "plugins/other"),
    )
    underlying = _FakeUnderlyingSandbox()
    template = {
        "packages": [
            {
                "kind": "claude-plugin",
                "protocol": "https",
                "url": "https://example.com/team/plugins.git",
                "branch": "main",
                "paths": ["plugins/valid", "plugins/other"],
            }
        ]
    }

    await plugin_cache.prepare_agent_runtime_plugin_cache(
        object(), template, get_underlying_sandbox_fn=lambda _sbx: underlying
    )

    assert (cache_dir / ".plugin-cache-hash").is_file()
    assert (cache_dir / ".plugin-cache-manifest").is_file()
