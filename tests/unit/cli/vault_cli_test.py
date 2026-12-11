"""Native ``astrabox vault`` CLI end-to-end against Vault routes and secrecy checks."""

from __future__ import annotations

import base64
import io
import json
import sys
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from astrabox.api.routes import vaults as vault_routes
from astrabox.api.routes._shared import handle_api_error, handle_request_validation_error
from astrabox.cli import main, vaults as vault_cli
from astrabox.cli.client import ApiClient
from astrabox.cli.output import EXIT_AUTH, EXIT_CONFLICT, EXIT_FAILED, EXIT_OK, EXIT_USAGE
from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.core.service.orchestrator.credential_binding_service import CredentialBindingService
from astrabox.core.service.orchestrator.vault_service import VaultService
from astrabox.providers import register_builtin_providers

_SECRET_ONE = "ghp_SUPER_SECRET_SENTINEL_11111"
_SECRET_TWO = "ghp_ROTATED_SECRET_SENTINEL_22222"


class _MemorySecretStore:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    async def put(self, *, scope: str, key: str, value: str) -> None:
        self.values[(scope, key)] = value

    async def get(self, *, scope: str, key: str) -> str | None:
        return self.values.get((scope, key))

    async def delete(self, *, scope: str, key: str) -> None:
        self.values.pop((scope, key), None)

    async def purge_scope(self, *, scope: str) -> None:
        for k in [pair for pair in self.values if pair[0] == scope]:
            del self.values[k]


class _MemoryVaultRepo:
    def __init__(self) -> None:
        self.vaults: dict[str, dict[str, Any]] = {}
        self.credentials: dict[str, dict[str, Any]] = {}
        self._vault_seq = 0
        self._cred_seq = 0

    async def create_vault(self, doc: dict[str, Any]) -> dict[str, Any]:
        self._vault_seq += 1
        vault_id = f"vlt-{self._vault_seq}"
        stored = {
            "vault_id": vault_id,
            "archived_at": None,
            "created_at": "2026-12-03T00:00:00Z",
            "updated_at": "2026-12-03T00:00:00Z",
            **doc,
        }
        self.vaults[vault_id] = stored
        return dict(stored)

    async def list_vaults(self, *, org_id: str) -> list[dict[str, Any]]:
        return [dict(v) for v in self.vaults.values() if v.get("org_id") == org_id]

    async def get_vault(self, vault_id: str) -> dict[str, Any] | None:
        v = self.vaults.get(vault_id)
        return dict(v) if v is not None else None

    async def archive_vault(
        self,
        vault_id: str,
        *,
        org_id: str,
        ensure_unbound: Any = None,
        secrets: Any = None,
    ) -> dict[str, Any] | None:
        v = self.vaults.get(vault_id)
        if v is None or v.get("org_id") != org_id:
            return None
        if ensure_unbound is not None:
            await ensure_unbound()
        if secrets is not None:
            await secrets(None)
        v["archived_at"] = "2026-12-03T01:00:00Z"
        v["updated_at"] = "2026-12-03T01:00:00Z"
        for c in self.credentials.values():
            if c.get("vault_id") == vault_id and c.get("archived_at") is None:
                c["archived_at"] = "2026-12-03T01:00:00Z"
                c["updated_at"] = "2026-12-03T01:00:00Z"
        return dict(v)

    async def delete_vault(
        self,
        vault_id: str,
        *,
        org_id: str,
        ensure_unbound: Any = None,
        secrets: Any = None,
    ) -> bool:
        v = self.vaults.get(vault_id)
        if v is None or v.get("org_id") != org_id:
            return False
        if ensure_unbound is not None:
            await ensure_unbound()
        if secrets is not None:
            await secrets(None)
        for cid in [k for k, c in self.credentials.items() if c.get("vault_id") == vault_id]:
            del self.credentials[cid]
        return self.vaults.pop(vault_id, None) is not None

    async def create_credential(
        self,
        doc: dict[str, Any],
        *,
        max_active: int | None = None,
        secrets: Any = None,
    ) -> dict[str, Any]:
        _ = max_active
        if secrets is not None:
            await secrets(None)
        self._cred_seq += 1
        cid = str(doc.get("credential_id") or f"cred-{self._cred_seq}")
        stored = {
            "archived_at": None,
            "created_at": "2026-12-03T00:00:00Z",
            "updated_at": "2026-12-03T00:00:00Z",
            **doc,
            "credential_id": cid,
        }
        self.credentials[cid] = stored
        return dict(stored)

    async def list_credentials(
        self, vault_id: str | list[str], *, active_only: bool = False
    ) -> list[dict[str, Any]]:
        wanted = {vault_id} if isinstance(vault_id, str) else set(vault_id)
        rows = [
            dict(c)
            for c in self.credentials.values()
            if str(c.get("vault_id") or "") in wanted
            and (not active_only or not c.get("archived_at"))
        ]
        return rows

    async def get_credential(self, credential_id: str) -> dict[str, Any] | None:
        c = self.credentials.get(credential_id)
        return dict(c) if c is not None else None

    async def update_credential(
        self,
        credential_id: str,
        *,
        vault_id: str,
        updates: dict[str, Any],
        secrets: Any = None,
    ) -> dict[str, Any] | None:
        c = self.credentials.get(credential_id)
        if c is None or c.get("vault_id") != vault_id or c.get("archived_at") is not None:
            return None
        if secrets is not None:
            await secrets(None)
        c.update(updates)
        c["updated_at"] = "2026-12-03T00:30:00Z"
        return dict(c)

    async def archive_credential(
        self,
        credential_id: str,
        *,
        vault_id: str,
        secrets: Any = None,
    ) -> dict[str, Any] | None:
        c = self.credentials.get(credential_id)
        if c is None or c.get("vault_id") != vault_id:
            return None
        if secrets is not None:
            await secrets(None)
        c["archived_at"] = "2026-12-03T00:45:00Z"
        c["updated_at"] = "2026-12-03T00:45:00Z"
        return dict(c)

    async def delete_credential(
        self,
        credential_id: str,
        *,
        vault_id: str,
        secrets: Any = None,
    ) -> bool:
        c = self.credentials.get(credential_id)
        if c is None or c.get("vault_id") != vault_id:
            return False
        if secrets is not None:
            await secrets(None)
        del self.credentials[credential_id]
        return True


class _MemoryAgentRepo:
    def __init__(self) -> None:
        self.bound_agents: list[dict[str, Any]] = [
            {
                "agent_id": "agent-1",
                "name": "sample-agent",
                "credential_vault_ids": ["vlt-1"],
            }
        ]

    async def list_agents_by_credential_vault_id(self, vault_id: str) -> list[dict[str, Any]]:
        return [
            dict(agent)
            for agent in self.bound_agents
            if vault_id in (agent.get("credential_vault_ids") or [])
        ]


class _MemoryAssistantRepo:
    async def list_assistants_by_credential_vault_id(self, vault_id: str) -> list[dict[str, Any]]:
        _ = vault_id
        return []


class _MemoryDefaultsRepo:
    async def list_by_credential_vault_id(self, vault_id: str) -> list[dict[str, Any]]:
        _ = vault_id
        return []


@pytest.fixture
def vault_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    register_builtin_providers()
    monkeypatch.delenv("ASTRABOX_SECRET_STORE", raising=False)
    monkeypatch.setenv(
        "ASTRABOX_VAULT_MASTER_KEY", base64.urlsafe_b64encode(b"v" * 32).decode()
    )

    repo = _MemoryVaultRepo()
    secret_store = _MemorySecretStore()
    agent_repo = _MemoryAgentRepo()
    service = VaultService(vault_repo=repo)  # type: ignore[arg-type]
    monkeypatch.setattr(service, "_store", lambda: secret_store)
    bindings = CredentialBindingService(
        vault_service=service,
        agent_repo=agent_repo,  # type: ignore[arg-type]
        assistant_repo=_MemoryAssistantRepo(),  # type: ignore[arg-type]
        defaults_repo=_MemoryDefaultsRepo(),  # type: ignore[arg-type]
    )

    async def _resolve_user(request: Request) -> UserContext:
        auth = request.headers.get("Authorization", "")
        if auth == "Bearer admin-token":
            return UserContext(user_id="admin-1", org_id="org-1", roles=["admin"])
        if auth == "Bearer member-token":
            raise APIError(code="FORBIDDEN", message="admin access required", status_code=403)
        raise APIError(code="AUTH_REQUIRED", message="authentication required", status_code=401)

    monkeypatch.setattr(vault_routes, "_registered_on", None)
    monkeypatch.setattr(vault_routes, "VaultService", lambda: service)
    monkeypatch.setattr(
        vault_routes, "CredentialBindingService", lambda vault_service=None: bindings
    )
    monkeypatch.setattr(vault_routes, "get_current_user_context", _resolve_user)

    app = FastAPI()
    app.add_exception_handler(APIError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_request_validation_error)
    vault_routes.register_vault_routes(app)

    test_client = TestClient(app)

    def dispatch(request: httpx.Request) -> httpx.Response:
        res = test_client.request(
            request.method,
            str(request.url),
            headers=dict(request.headers),
            content=request.content,
        )
        return httpx.Response(res.status_code, headers=res.headers, content=res.content)

    monkeypatch.setattr(
        vault_cli,
        "ApiClient",
        partial(ApiClient, transport=httpx.MockTransport(dispatch)),
    )
    return {
        "repo": repo,
        "service": service,
        "agent_repo": agent_repo,
        "secret_store": secret_store,
    }


def _run_vault(
    *argv: str,
    token: str | None = "admin-token",
    output: str = "json",
) -> int:
    args = ["vault", *argv, "--endpoint", "https://deployment.example", "-o", output]
    if token is not None:
        args.extend(["--token", token])
    return main(args)


def test_vault_and_credential_lifecycle_via_cli_never_echoes_secrets(
    vault_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    meta_file = tmp_path / "vault-meta.json"
    meta_file.write_text('{"purpose": "ci-automation"}', encoding="utf-8")

    assert _run_vault("create", "GitHub Vault", "--metadata-file", str(meta_file)) == EXIT_OK
    created_vault = json.loads(capsys.readouterr().out)
    vault_id = created_vault["vault_id"]
    assert created_vault["display_name"] == "GitHub Vault"
    assert created_vault["metadata"] == {"purpose": "ci-automation"}

    assert _run_vault("list", output="table") == EXIT_OK
    list_table = capsys.readouterr().out
    assert "VAULT_ID" in list_table
    assert vault_id in list_table

    assert _run_vault("get", vault_id) == EXIT_OK
    fetched_vault = json.loads(capsys.readouterr().out)
    assert fetched_vault["vault_id"] == vault_id

    # Create a write-only http_basic credential via stdin (-f -).
    stdin_payload = json.dumps(
        {
            "type": "http_basic",
            "url": "https://github.com/owner/private-repo.git",
            "username": "x-access-token",
            "password": _SECRET_ONE,
        }
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_payload))
    assert _run_vault("credential", "create", vault_id, "-f", "-", "--display-name", "GitHub PAT") == EXIT_OK
    created_cred = json.loads(capsys.readouterr().out)
    cred_id = created_cred["credential_id"]
    assert created_cred["auth"]["type"] == "http_basic"
    assert _SECRET_ONE not in json.dumps(created_cred)
    assert vault_env["secret_store"].values[(f"vault/{vault_id}", f"{cred_id}/password")] == _SECRET_ONE

    assert _run_vault("credential", "list", vault_id, output="table") == EXIT_OK
    cred_table = capsys.readouterr()
    assert cred_id in cred_table.out
    assert "http_basic" in cred_table.out
    assert _SECRET_ONE not in cred_table.out + cred_table.err

    # Rotate secret from a YAML file (-f <path>).
    rotate_file = tmp_path / "rotate.yaml"
    rotate_file.write_text(
        f"display_name: Rotated PAT\nauth:\n  password: {_SECRET_TWO}\n",
        encoding="utf-8",
    )
    assert _run_vault("credential", "update", vault_id, cred_id, "-f", str(rotate_file)) == EXIT_OK
    updated_cred = json.loads(capsys.readouterr().out)
    assert updated_cred["display_name"] == "Rotated PAT"
    assert _SECRET_TWO not in json.dumps(updated_cred)
    assert vault_env["secret_store"].values[(f"vault/{vault_id}", f"{cred_id}/password")] == _SECRET_TWO

    assert _run_vault("bindings", vault_id) == EXIT_OK
    bindings = json.loads(capsys.readouterr().out)
    assert bindings[0]["target_id"] == "agent-1"

    assert _run_vault("archive", vault_id) == EXIT_CONFLICT
    assert json.loads(capsys.readouterr().out)["code"] == "VAULT_IN_USE"

    assert _run_vault("credential", "archive", vault_id, cred_id) == EXIT_OK
    archived_cred = json.loads(capsys.readouterr().out)
    assert archived_cred["archived_at"] is not None
    assert (f"vault/{vault_id}", f"{cred_id}/password") not in vault_env["secret_store"].values

    assert _run_vault("credential", "delete", vault_id, cred_id, "--yes") == EXIT_OK
    deleted_cred = json.loads(capsys.readouterr().out)
    assert deleted_cred == {"vault_id": vault_id, "credential_id": cred_id, "deleted": True}

    vault_env["agent_repo"].bound_agents.clear()
    assert _run_vault("archive", vault_id) == EXIT_OK
    archived_vault = json.loads(capsys.readouterr().out)
    assert archived_vault["archived_at"] is not None
    assert vault_env["secret_store"].values == {}

    assert _run_vault("delete", vault_id, "--yes") == EXIT_OK
    deleted_vault = json.loads(capsys.readouterr().out)
    assert deleted_vault == {"vault_id": vault_id, "deleted": True}
    assert vault_env["secret_store"].values == {}


def test_vault_cli_auth_validation_and_secret_redaction_on_errors(
    vault_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _ = vault_env

    # Anonymous -> 401 -> EXIT_AUTH
    assert _run_vault("list", token=None) == EXIT_AUTH
    assert json.loads(capsys.readouterr().out)["code"] == "AUTH_REQUIRED"

    # Non-admin -> 403 -> EXIT_AUTH
    assert _run_vault("list", token="member-token") == EXIT_AUTH
    assert json.loads(capsys.readouterr().out)["code"] == "FORBIDDEN"

    # Create a vault to test credential validation failures
    assert _run_vault("create", "Validation Vault") == EXIT_OK
    vault_id = json.loads(capsys.readouterr().out)["vault_id"]

    # Update with neither -f nor --display-name -> EXIT_USAGE
    assert _run_vault("credential", "update", vault_id, "cred-1") == EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # Malformed YAML containing a secret sentinel must fail with EXIT_USAGE without echoing it.
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"type: [unclosed\npassword: {_SECRET_ONE}\n"))
    assert _run_vault("credential", "create", vault_id, "-f", "-") == EXIT_USAGE
    captured = capsys.readouterr()
    assert _SECRET_ONE not in captured.out + captured.err

    # Server-rejected auth payload returns EXIT_FAILED and never echoes the secret.
    bad_file = tmp_path / "bad-auth.json"
    bad_file.write_text(
        json.dumps({"type": "unknown_kind", "token": _SECRET_ONE}),
        encoding="utf-8",
    )
    assert _run_vault("credential", "create", vault_id, "-f", str(bad_file)) == EXIT_FAILED
    bad_captured = capsys.readouterr()
    assert _SECRET_ONE not in bad_captured.out + bad_captured.err
    assert json.loads(bad_captured.out)["ok"] is False
