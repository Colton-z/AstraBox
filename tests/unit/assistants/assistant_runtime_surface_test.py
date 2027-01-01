"""Tests for Assistant runtime surface fallback when Secure Access is disabled."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from astrabox.core.service.orchestrator.assistant import assistant_service
from astrabox.core.service.orchestrator.engine import hermes as _hermes  # noqa: F401


def test_hermes_runtime_surface_falls_back_to_conversations_without_secure_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        assistant_service,
        "load_astrabox_settings",
        lambda: SimpleNamespace(sandbox_secure_access_enabled=False),
    )
    surface = assistant_service._runtime_surface("assistant", {})
    assert surface is not None
    assert surface["conversations"] is True
    assert surface["panel"] is False
    assert surface["panel_opens_in_new_tab"] is False


def test_hermes_runtime_surface_keeps_panel_with_secure_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        assistant_service,
        "load_astrabox_settings",
        lambda: SimpleNamespace(sandbox_secure_access_enabled=True),
    )
    surface = assistant_service._runtime_surface("assistant", {})
    assert surface is not None
    assert surface["conversations"] is True
    assert surface["panel"] is True
