"""CLI e2e — the developer command surface against a live deployment.

Every case here runs the real console script in its own process, because the
exit code and stdout *are* the contract: a script or an assistant branches on
them, and calling ``main()`` in-process would prove neither.

The journey mirrors what an assistant configuring a deployment actually does:
read the field contract, read what is there, export it, prove the export is a
document apply accepts, then create and remove a resource of its own.

Run it explicitly (deselected in the default unit run):

    .venv/bin/python -m pytest tests/e2e/api/test_cli_journey.py -m e2e -s
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.e2e.api._sandbox_helpers import (
    data,
    delete_session,
    get_session,
    poll_until_ready,
)

pytestmark = pytest.mark.e2e

#: Exit codes the surface promises (astrabox/cli/output.py).
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_AUTH = 3
EXIT_CONFLICT = 5


class CliResult:
    """One completed CLI invocation."""

    def __init__(self, completed: subprocess.CompletedProcess[str]) -> None:
        self.code = completed.returncode
        self.out = completed.stdout
        self.err = completed.stderr

    def json(self) -> Any:
        """stdout parsed as JSON, with the raw text in the failure message."""
        try:
            return json.loads(self.out)
        except ValueError as exc:  # pragma: no cover - reported, not handled
            raise AssertionError(f"stdout was not JSON: {self.out[:400]}") from exc


def _agent_environment(cli: Any) -> dict[str, Any]:
    """Choose an enabled RuntimeProfile that advertises Agent Sessions."""
    runtime_profiles = cli("get", "runtime_profiles", "-o", "json").json()
    environment = next(
        (
            row
            for row in runtime_profiles
            if row.get("enabled") is not False
            and "agent_chat" in row.get("supported_session_kinds", [])
        ),
        None,
    )
    assert environment is not None, "deployment offers no enabled Agent RuntimeProfile"
    return environment


def _assistant_environment(cli: Any) -> dict[str, Any]:
    """Choose an enabled RuntimeProfile that advertises only Assistant Sessions."""
    runtime_profiles = cli("get", "runtime_profiles", "-o", "json").json()
    environment = next(
        (
            row
            for row in runtime_profiles
            if row.get("enabled") is not False
            and "assistant_chat" in row.get("supported_session_kinds", [])
            and "agent_chat" not in row.get("supported_session_kinds", [])
        ),
        None,
    )
    assert environment is not None, "deployment offers no Assistant-only RuntimeProfile"
    return environment


@pytest.fixture(scope="session")
def cli(e2e_base_url: str) -> Any:
    """Invoke the installed CLI against the deployment under test."""
    token = ""
    raw = os.getenv("ASTRABOX_E2E_AUTH_TOKEN_FILE", "")
    if raw:
        token = Path(raw).read_text(encoding="utf-8").strip()

    def run(
        *args: str, expect: int | None = EXIT_OK, token_file: Path | None = None,
        stdin: str | None = None,
    ) -> CliResult:
        env = {**os.environ, "ASTRABOX_ENDPOINT": e2e_base_url}
        credential = token_file.read_text(encoding="utf-8").strip() if token_file else token
        if credential:
            env["ASTRABOX_TOKEN"] = credential
        else:
            env.pop("ASTRABOX_TOKEN", None)
        # The console script may not be on PATH in every harness; the module
        # entry point is the same code either way.
        completed = subprocess.run(
            [sys.executable, "-c", "import sys;from astrabox.cli import main;sys.exit(main(sys.argv[1:]))", *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )
        result = CliResult(completed)
        if expect is not None:
            assert result.code == expect, (
                f"astrabox {' '.join(args)} exited {result.code}, expected {expect}\n"
                f"stdout: {result.out[:500]}\nstderr: {result.err[:500]}"
            )
        return result

    return run


def test_status_reports_a_live_deployment(cli: Any) -> None:
    """The command a caller runs before anything else must agree with the
    deployment the rest of this suite is talking to."""
    payload = cli("status", "-o", "json").json()

    assert payload["healthy"] is True
    assert payload["ready"] is True


def test_schema_serves_the_write_contract(cli: Any) -> None:
    """This is the field list an assistant writes an astrabox.yaml from. It
    comes from the deployment, so an empty or unversioned answer means the
    caller is guessing."""
    payload = cli("schema", "agent", "-o", "json").json()

    assert payload["version"], "the agent schema carries no version"
    fields = {field["key"]: field for field in payload["fields"]}
    for required in ("name", "model", "runtime_profile_name"):
        assert fields[required].get("required") is True, f"{required} is not required"


def test_get_lists_what_the_deployment_holds(cli: Any) -> None:
    runtime_profiles = cli("get", "runtime_profiles", "-o", "json").json()

    assert isinstance(runtime_profiles, list) and runtime_profiles, "no runtime_profiles to configure against"
    assert all("name" in row for row in runtime_profiles)


def test_a_missing_resource_exits_failed_not_zero(cli: Any) -> None:
    """A caller must be able to tell "absent" from "found" by exit code alone."""
    result = cli("get", "agents", f"absent-{uuid.uuid4().hex}", "-o", "json", expect=EXIT_FAILED)

    assert result.json()["ok"] is False


def test_export_round_trips_through_diff(cli: Any, tmp_path: Path) -> None:
    """On an unambiguous deployment, what export writes, apply accepts.

    The assertion is that nothing would be *created* — every exported resource
    is recognised as already present. It is deliberately not "everything is
    unchanged": an environment's stored secret comes back masked, so a document
    carrying the mask reports that field as differing on every diff while the
    write stays idempotent.
    """
    document = tmp_path / "astrabox.yaml"
    cli("init", "--from-deployment", "-f", str(document), "-o", "json")

    assert document.is_file(), "init --from-deployment wrote no document"
    rows = cli("diff", "-f", str(document), "-o", "json").json()["resources"]

    assert rows, "the exported document declared nothing"
    created = [row for row in rows if row["action"] == "create"]
    assert not created, f"the export is not round-trippable; apply would create {created}"

    # Agents carry no masked field, so their round trip must be exact. This is
    # the assertion that catches a comparison reading a nested field at the
    # wrong place: `display_name` is stored at `display_meta.display_name`, and
    # a flat lookup reports it as changed on every run forever.
    drifting = [
        row for row in rows if row["kind"] == "agent" and row["action"] != "unchanged"
    ]
    assert not drifting, (
        "an exported Agent does not converge against the deployment it came from: "
        f"{drifting}"
    )


def test_apply_creates_then_destroy_removes(
    cli: Any, e2e_client: httpx.Client, tmp_path: Path
) -> None:
    """The write half, end to end, on a resource this test owns.

    A document declaring one Agent must produce exactly one create, be
    unchanged on a second diff, appear in `get`, and leave nothing behind.
    """
    environment = _agent_environment(cli)
    runtime_profile_name = str(environment["name"])
    models = e2e_client.get(
        f"/api/v1/admin/runtime-profiles/{runtime_profile_name}/models"
    ).json()["data"]["models"]
    model = models[0] if models else "claude-opus-5"

    name = f"cli-e2e-{uuid.uuid4().hex[:8]}"
    document = tmp_path / "astrabox.yaml"
    document.write_text(
        "version: 1\n"
        "agents:\n"
        f"  - name: {name}\n"
        f"    model: {model}\n"
        f"    runtime_profile_name: {runtime_profile_name}\n"
        "    enabled: true\n"
        "    prepared_capacity: 0\n",
        encoding="utf-8",
    )

    try:
        planned = cli("diff", "-f", str(document), "-o", "json").json()["resources"]
        assert [row["action"] for row in planned] == ["create"]

        applied = cli("apply", "-f", str(document), "-o", "json").json()
        assert [row["action"] for row in applied["resources"]] == ["create"]
        assert applied["dry_run"] is False

        again = cli("diff", "-f", str(document), "-o", "json").json()["resources"]
        assert [row["action"] for row in again] == ["unchanged"], (
            f"applying the same document twice does not converge: {again}"
        )

        listed = cli("get", "agents", name, "-o", "json").json()
        assert listed["name"] == name
        assert listed["model"] == model
    finally:
        cli("destroy", "-f", str(document), "--yes", "-o", "json", expect=None)

    survivors = [
        row for row in cli("get", "agents", "-o", "json").json() if row.get("name") == name
    ]
    assert not survivors, f"destroy left the Agent behind: {survivors}"


def test_cli_applies_partial_agent_configuration(
    cli: Any, e2e_client: httpx.Client, tmp_path: Path,
) -> None:
    """A category-only update converges while keeping the stored Agent definition."""
    suffix = uuid.uuid4().hex[:8]
    catalog = "/api/v1/admin/agent-categories"
    with ExitStack() as cleanup:
        category = data(e2e_client.post(catalog, json={"name": f"CLI categories {suffix}"}))
        category_id = category["category_id"]
        cleanup.callback(e2e_client.delete, f"{catalog}/{category_id}")

        original = {
            "name": f"CLI partial Agent {suffix}",
            "model": "gemini-2.5-flash",
            "runtime_profile_name": _agent_environment(cli)["name"],
            "system": "Keep this Agent's instructions.",
            "enabled": False,
            "prepared_capacity": 0,
        }
        created = data(e2e_client.post("/api/v1/agents", json=original))
        agent_url = f"/api/v1/agents/{created['agent_id']}"
        cleanup.callback(e2e_client.delete, agent_url)
        access = data(e2e_client.put(f"{agent_url}/access", json={
            "visibility": "private", "admins": ["existing-manager"], "allowed_user_ids": [],
        }))
        before = data(e2e_client.get(agent_url))
        document = tmp_path / "astrabox.yaml"
        partial = {"name": original["name"], "categories": [category_id]}
        document.write_text(json.dumps({"version": 1, "agents": [partial]}), encoding="utf-8")

        planned = cli("diff", "-f", str(document), "-o", "json").json()["resources"]
        assert planned == [{
            "kind": "agent", "name": original["name"], "action": "update", "fields": ["categories"],
        }]
        assert data(e2e_client.get(agent_url)) == before
        assert cli("apply", "-f", str(document), "-o", "json").json()["resources"] == planned
        saved = data(e2e_client.get(agent_url))
        assert saved["categories"] == [category_id]
        assert {key: saved[key] for key in original} == original
        assert saved["version"] == before["version"] + 1
        assert data(e2e_client.get(f"{agent_url}/access")) == access

        for command in ("diff", "apply"):
            assert cli(command, "-f", str(document), "-o", "json").json()["resources"] == [{
                "kind": "agent", "name": original["name"], "action": "unchanged", "fields": [],
            }]
        assert data(e2e_client.get(agent_url))["version"] == saved["version"]

        missing_name = f"CLI incomplete Agent {suffix}"
        document.write_text(
            json.dumps({"version": 1, "agents": [{**partial, "name": missing_name}]}),
            encoding="utf-8",
        )
        for command in ("diff", "apply"):
            refused = cli(command, "-f", str(document), "-o", "json", expect=EXIT_FAILED).json()
            assert refused["code"] == "INVALID_REQUEST"
            assert refused["missing_fields"] == ["model", "runtime_profile_name"]
        assert all(row["name"] != missing_name for row in data(e2e_client.get("/api/v1/agents")))


def test_apply_refuses_an_assistant_only_environment(
    cli: Any, tmp_path: Path
) -> None:
    """An Agent write must fail before storing an unrunnable engine pairing."""
    environment = _assistant_environment(cli)
    name = f"cli-e2e-incompatible-{uuid.uuid4().hex[:8]}"
    document = tmp_path / "astrabox.yaml"
    document.write_text(
        "version: 1\n"
        "agents:\n"
        f"  - name: {name}\n"
        "    model: assistant-model-is-not-used\n"
        f"    runtime_profile_name: {environment['name']}\n",
        encoding="utf-8",
    )

    try:
        result = cli("apply", "-f", str(document), "-o", "json", expect=EXIT_FAILED)
        failure = result.json()
        assert failure["ok"] is False
        assert failure["code"] == "INVALID_REQUEST"
        assert "session_kind='agent_chat'" in failure["error"]
    finally:
        # If an older Server accepted the bad write, retain the red result but
        # remove the test-owned record before another run starts.
        cli("destroy", "-f", str(document), "--yes", "-o", "json", expect=None)

    survivors = [
        row for row in cli("get", "agents", "-o", "json").json()
        if row.get("name") == name
    ]
    assert not survivors, f"the rejected Agent was stored: {survivors}"


@pytest.mark.deployment_shape
def test_cli_manages_agent_categories_and_access(
    cli: Any, e2e_client: httpx.Client, e2e_base_url: str, tmp_path: Path
) -> None:
    member_token = Path(os.environ["ASTRABOX_E2E_MEMBER_TOKEN_FILE"])
    member_headers = {"Authorization": "Bearer " + member_token.read_text(encoding="utf-8").strip()}
    suffix = uuid.uuid4().hex[:8]
    catalog = "/api/v1/admin/agent-categories"
    name = f"CLI category {suffix}"

    with httpx.Client(base_url=e2e_base_url, headers=member_headers) as member, ExitStack() as cleanup:
        principal = data(member.get("/api/v1/user/current"))
        assert "admin" not in principal["roles"]
        old_category = data(e2e_client.post(catalog, json={"name": f"Existing {suffix}"}))
        old_category_id = old_category["category_id"]
        cleanup.callback(e2e_client.delete, f"{catalog}/{old_category_id}")

        category = cli("agent", "category", "create", name, "-o", "json").json()
        category_id = category["category_id"]
        cleanup.callback(e2e_client.delete, f"{catalog}/{category_id}")
        assert category["name"] == name
        assert cli("get", "agent-categories", name, "-o", "json").json() == category
        assert cli(
            "get", "agent-categories", category_id, "-o", "json", token_file=member_token,
        ).json() == category
        duplicate = cli("agent", "category", "create", name, "-o", "json", expect=EXIT_CONFLICT)
        assert duplicate.json()["code"] == "AGENT_CATEGORY_NAME_TAKEN"
        unauthorized_name = f"Unauthorized {suffix}"
        denied = cli(
            "agent", "category", "create", unauthorized_name, "-o", "json",
            expect=EXIT_AUTH, token_file=member_token,
        )
        assert denied.json()["status"] == 403
        catalog_rows = data(e2e_client.get(catalog))
        assert [row["category_id"] for row in catalog_rows if row["name"] == name] == [category_id]
        assert not any(row["name"] == unauthorized_name for row in catalog_rows)

        configuration = {
            "runtime_profile_name": _agent_environment(cli)["name"],
            "model": "gemini-2.5-flash",
            "prepared_capacity": 0,
        }
        old_config = {**configuration, "name": f"CLI existing {suffix}", "categories": [old_category_id]}
        new_config = {**configuration, "name": f"CLI new {suffix}"}
        old_id = data(e2e_client.post("/api/v1/agents", json=old_config))["agent_id"]
        cleanup.callback(e2e_client.delete, f"/api/v1/agents/{old_id}")
        new_id = data(e2e_client.post("/api/v1/agents", json=new_config))["agent_id"]
        cleanup.callback(e2e_client.delete, f"/api/v1/agents/{new_id}")
        old_access_path = f"/api/v1/agents/{old_id}/access"
        old_access = data(e2e_client.put(old_access_path, json={
            "visibility": "allowlist",
            "admins": ["existing-agent-manager"],
            "allowed_user_ids": [principal["user_id"]],
        }))
        assert member.get(f"/api/v1/agents/{new_id}").status_code == 404

        document = tmp_path / "astrabox.yaml"
        document.write_text(json.dumps({"version": 1, "agents": [
            {**old_config, "categories": [old_category_id, category_id]},
            {**new_config, "categories": [category_id]},
        ]}), encoding="utf-8")
        for expected_action in ("update", "unchanged"):
            applied = cli("apply", "-f", str(document), "-o", "json").json()
            assert [row["action"] for row in applied["resources"]] == [expected_action] * 2
        assert data(e2e_client.get(f"/api/v1/agents/{old_id}"))["categories"] == [
            old_category_id, category_id,
        ]
        assert data(e2e_client.get(f"/api/v1/agents/{new_id}"))["categories"] == [category_id]
        assert data(e2e_client.get(old_access_path)) == old_access

        public_policy = cli(
            "agent", "access", "set", new_id, "--visibility", "public",
            "--admins", "new-agent-manager", "--allowed-user-ids", "-o", "json",
        ).json()
        assert public_policy["visibility"] == "public"
        assert public_policy["admins"] == ["new-agent-manager"]
        assert public_policy["allowed_user_ids"] == []
        assert cli("agent", "access", "show", new_id, "-o", "json").json() == public_policy

        denied = cli(
            "agent", "access", "set", new_id, "--visibility", "private",
            "--admins", "--allowed-user-ids", "-o", "json", expect=EXIT_AUTH, token_file=member_token,
        )
        assert denied.json()["status"] == 403
        assert data(e2e_client.get(f"/api/v1/agents/{new_id}/access")) == public_policy
        assert cli("get", "agents", new_id, "-o", "json", token_file=member_token).json()["agent_id"] == new_id
        session_id = data(member.post(f"/api/v1/agents/{new_id}/conversations", json={}))["session_id"]
        cleanup.callback(delete_session, member, session_id)
        poll_until_ready(member, session_id)
        assert get_session(member, session_id)["agent_id"] == new_id


@pytest.mark.deployment_shape
def test_cli_maintains_agent_categories(cli: Any, e2e_client: httpx.Client) -> None:
    suffix = uuid.uuid4().hex[:8]
    catalog = "/api/v1/agent-categories"
    admin_catalog = "/api/v1/admin/agent-categories"
    assert not data(e2e_client.get(catalog)), "reordering requires an isolated category catalog"
    with ExitStack() as cleanup:
        category = data(e2e_client.post(admin_catalog, json={"name": f"Category {suffix}"}))
        category_id = category["category_id"]
        cleanup.callback(e2e_client.delete, f"{admin_catalog}/{category_id}")
        other = cli("agent", "category", "create", f"Keep {suffix}", "-o", "json").json()
        other_id = other["category_id"]
        cleanup.callback(e2e_client.delete, f"{admin_catalog}/{other_id}")
        agent = data(e2e_client.post("/api/v1/agents", json={
            "name": f"CLI category maintenance {suffix}",
            "model": "gemini-2.5-flash",
            "runtime_profile_name": _agent_environment(cli)["name"],
            "prepared_capacity": 0,
            "categories": [category_id, other_id],
        }))
        agent_url = f"/api/v1/agents/{agent['agent_id']}"
        cleanup.callback(e2e_client.delete, agent_url)
        access = data(e2e_client.get(f"{agent_url}/access"))

        new_name = f"Renamed {suffix}"
        renamed = cli("agent", "category", "rename", category_id, new_name, "-o", "json").json()
        assert renamed["category_id"] == category_id
        assert cli("get", "agent-categories", new_name, "-o", "json").json() == renamed
        assert data(e2e_client.get(agent_url))["categories"] == [category_id, other_id]

        order = [other_id, category_id]
        ordered = cli("agent", "category", "reorder", *order, "-o", "json").json()
        assert [row["category_id"] for row in ordered] == order
        assert data(e2e_client.get(catalog)) == ordered

        cli("agent", "category", "delete", category_id, "-o", "json", expect=2)
        assert data(e2e_client.get(catalog)) == ordered
        removed = cli("agent", "category", "delete", category_id, "--yes", "-o", "json").json()
        assert removed == {"category_id": category_id, "unbound_agents": 1}
        assert [row["category_id"] for row in data(e2e_client.get(catalog))] == [other_id]
        saved = data(e2e_client.get(agent_url))
        assert saved["categories"] == [other_id]
        assert saved["version"] == agent["version"] + 1
        assert data(e2e_client.get(f"{agent_url}/access")) == access


def test_cli_manages_agent_vault_bindings(cli: Any, e2e_client: httpx.Client) -> None:
    suffix = uuid.uuid4().hex[:8]
    vault_name = f"CLI credentials {suffix}"
    test_secret = f"test-only-credential-{suffix}"
    vaults_url = "/api/v1/admin/vaults"
    with ExitStack() as cleanup:
        primary = data(e2e_client.post(vaults_url, json={"display_name": vault_name}))
        primary_id = primary["vault_id"]
        cleanup.callback(e2e_client.delete, f"{vaults_url}/{primary_id}")
        secondary_id = data(e2e_client.post(vaults_url, json={"display_name": f"Other {suffix}"}))["vault_id"]
        cleanup.callback(e2e_client.delete, f"{vaults_url}/{secondary_id}")
        data(e2e_client.post(f"{vaults_url}/{primary_id}/credentials", json={
            "auth": {
                "type": "static_bearer",
                "mcp_server_url": "https://credentials.example/mcp",
                "token": test_secret,
            },
        }))
        agent = data(e2e_client.post("/api/v1/agents", json={
            "name": f"CLI vault binding {suffix}",
            "model": "gemini-2.5-flash",
            "runtime_profile_name": _agent_environment(cli)["name"],
            "prepared_capacity": 0,
        }))
        agent_id = agent["agent_id"]
        cleanup.callback(e2e_client.delete, f"/api/v1/agents/{agent_id}")
        binding_url = f"/api/v1/admin/agents/{agent_id}/credential-vaults"

        listed = cli("get", "vaults", vault_name, "-o", "json")
        assert listed.json()["vault_id"] == primary_id
        assert test_secret not in listed.out + listed.err
        assert cli("agent", "vaults", "show", agent_id, "-o", "json").json()["vault_ids"] == []

        ordered = [secondary_id, primary_id]
        bound = cli("agent", "vaults", "set", agent_id, "--vault-ids", *ordered, "-o", "json")
        assert test_secret not in bound.out + bound.err
        assert bound.json()["vault_ids"] == ordered
        assert data(e2e_client.get(binding_url))["vault_ids"] == ordered
        shown = cli("agent", "vaults", "show", agent_id, "-o", "json")
        assert shown.json() == data(e2e_client.get(binding_url))
        assert test_secret not in shown.out + shown.err


@pytest.mark.deployment_shape
def test_cli_manages_assistant_vault_bindings(
    cli: Any, e2e_client: httpx.Client, e2e_base_url: str
) -> None:
    member_token = Path(os.environ["ASTRABOX_E2E_MEMBER_TOKEN_FILE"])
    member_headers = {"Authorization": "Bearer " + member_token.read_text(encoding="utf-8").strip()}
    suffix = uuid.uuid4().hex[:8]
    with httpx.Client(base_url=e2e_base_url, headers=member_headers) as owner, ExitStack() as cleanup:
        vault = data(e2e_client.post("/api/v1/admin/vaults", json={
            "display_name": f"Assistant credentials {suffix}",
        }))
        vault_id = vault["vault_id"]
        cleanup.callback(e2e_client.delete, f"/api/v1/admin/vaults/{vault_id}")
        assistant = data(owner.post("/api/v1/assistants", json={
            "display_name": f"CLI Assistant {suffix}",
            "runtime_profile_name": _assistant_environment(cli)["name"],
            "model_config_override": {"model_name": "gemini-2.5-flash"},
        }))
        assistant_id = assistant["assistant_id"]
        cleanup.callback(owner.delete, f"/api/v1/assistants/{assistant_id}")
        binding_url = f"/api/v1/admin/assistants/{assistant_id}/credential-vaults"
        assert data(e2e_client.get(binding_url))["vault_ids"] == []
        assert e2e_client.get(f"/api/v1/assistants/{assistant_id}").status_code == 404

        bound = cli(
            "assistant", "vaults", "set", assistant_id, "--vault-ids", vault_id, "-o", "json",
        ).json()
        assert bound["target_id"] == assistant_id
        assert bound["vault_ids"] == [vault_id]
        assert cli("assistant", "vaults", "show", assistant_id, "-o", "json").json() == bound
        assert data(e2e_client.get(binding_url)) == bound

        denied = cli(
            "assistant", "vaults", "set", assistant_id, "--vault-ids", "-o", "json",
            expect=EXIT_AUTH, token_file=member_token,
        )
        assert denied.json()["status"] == 403
        assert data(e2e_client.get(binding_url))["vault_ids"] == [vault_id]
        cleared = cli(
            "assistant", "vaults", "set", assistant_id, "--vault-ids", "-o", "json",
        ).json()
        assert cleared["vault_ids"] == []
        assert data(e2e_client.get(binding_url)) == cleared


def test_dry_run_apply_writes_nothing(cli: Any, tmp_path: Path) -> None:
    """--dry-run must be the same reads with none of the writes, or a caller
    cannot use it to preview against a deployment it does not own."""
    name = f"cli-e2e-dry-{uuid.uuid4().hex[:8]}"
    environment = _agent_environment(cli)
    document = tmp_path / "astrabox.yaml"
    document.write_text(
        "version: 1\n"
        "agents:\n"
        f"  - name: {name}\n"
        "    model: claude-opus-5\n"
        f"    runtime_profile_name: {environment['name']}\n",
        encoding="utf-8",
    )

    payload = cli("apply", "-f", str(document), "--dry-run", "-o", "json").json()

    assert payload["dry_run"] is True
    assert [row["action"] for row in payload["resources"]] == ["create"]
    survivors = [
        row for row in cli("get", "agents", "-o", "json").json() if row.get("name") == name
    ]
    assert not survivors, "--dry-run created the Agent"


def test_the_mcp_facade_answers_the_same_deployment(cli: Any, e2e_base_url: str) -> None:
    """One implementation, two façades: the MCP tool must reach the deployment
    the argv command reaches, not a second code path with its own defaults."""
    env = {**os.environ, "ASTRABOX_ENDPOINT": e2e_base_url}
    raw = os.getenv("ASTRABOX_E2E_AUTH_TOKEN_FILE", "")
    if raw:
        env["ASTRABOX_TOKEN"] = Path(raw).read_text(encoding="utf-8").strip()
    requests = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "astrabox_get", "arguments": {"kind": "runtime_profiles"}},
                }
            ),
        ]
    )
    completed = subprocess.run(
        [sys.executable, "-c", "import sys;from astrabox.cli import main;sys.exit(main(sys.argv[1:]))",
         "mcp", "serve"],
        input=requests + "\n",
        capture_output=True, text=True, timeout=120, env=env,
    )

    assert completed.returncode == 0, completed.stderr[:500]
    answers = {
        message["id"]: message
        for message in (json.loads(line) for line in completed.stdout.splitlines() if line.strip())
    }
    assert set(answers) == {1, 2, 3}, "a notification drew a response, or one was lost"
    assert answers[2]["result"]["tools"], "tools/list returned nothing"
    listed = answers[3]["result"]
    assert listed["isError"] is False
    assert listed["structuredContent"]["items"], "the MCP tool saw no runtime_profiles"
