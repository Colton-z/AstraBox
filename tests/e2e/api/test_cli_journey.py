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
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.e2e.api._sandbox_helpers import (
    answer_in_history,
    data,
    delete_session,
    get_session,
    poll_until_ready,
    wait_for_pending_interaction,
    wait_until_settled,
)

pytestmark = pytest.mark.e2e

#: Exit codes the surface promises (astrabox/cli/output.py).
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_AUTH = 3
EXIT_UNREACHABLE = 4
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


@contextmanager
def _interrupt_stream_after_write(
    base_url: str, *, write_suffix: str, stall: bool = False,
) -> Iterator[str]:
    """Forward a real write, then drop or stall its stream."""
    saved = threading.Event()
    stop = threading.Event()

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.split("?", 1)[0].endswith("/stream") and saved.is_set():
                self.close_connection = True
                if stall:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    if not stop.wait(4):
                        self.wfile.write(b": keepalive\n\n")
                        stop.wait(8)
                return
            self.forward()

        def do_POST(self) -> None:
            self.forward()

        def forward(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            headers = {
                key: value for key, value in self.headers.items()
                if key.lower() in {"authorization", "content-type"}
            }
            upstream = httpx.request(
                self.command, base_url + self.path, headers=headers, content=body, timeout=10,
            )
            if self.command == "POST" and self.path.endswith(write_suffix) and upstream.is_success:
                saved.set()
            self.send_response(upstream.status_code)
            self.send_header("Content-Type", upstream.headers["Content-Type"])
            self.end_headers()
            self.wfile.write(upstream.content)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            stop.set()
            server.shutdown()
            thread.join(timeout=5)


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

def test_run_answers_a_task_end_to_end(
    cli: Any, e2e_client: httpx.Client, tmp_path: Path
) -> None:
    """The whole developer loop in one command: declare an Agent, apply it, and
    give it work.

    This is the case that needs a live deployment rather than a fake: a
    conversation exists before its sandbox does, so a turn sent the moment the
    session id comes back is refused with SESSION_BUSY. Nothing short of a real
    sandbox reproduces that window.
    """
    environment = _agent_environment(cli)
    runtime_profile_name = str(environment["name"])
    models = e2e_client.get(
        f"/api/v1/admin/runtime-profiles/{runtime_profile_name}/models"
    ).json()["data"]["models"]
    assert models, f"environment {runtime_profile_name} offers no model to run against"

    name = f"cli-e2e-run-{uuid.uuid4().hex[:8]}"
    document = tmp_path / "astrabox.yaml"
    document.write_text(
        "version: 1\n"
        "agents:\n"
        f"  - name: {name}\n"
        f"    model: {models[0]}\n"
        f"    runtime_profile_name: {runtime_profile_name}\n"
        "    system: Answer in one short sentence. Do not use tools.\n"
        "    enabled: true\n"
        "    prepared_capacity: 0\n",
        encoding="utf-8",
    )
    cli("apply", "-f", str(document), "-o", "json")

    try:
        payload = cli(
            "run", name, "What is 7 times 6? Reply with just the number, nothing else.",
            "--timeout", "150", "-o", "json",
        ).json()

        assert payload["session_id"], "run reported no session"
        assert not payload["errors"], f"the turn carried errors: {payload['errors']}"
        assert payload["pending_interaction"] is None, (
            "the Agent stopped to ask something; the prompt was meant to need no tool"
        )
        assert "42" in payload["text"], f"unexpected answer: {payload['text'][:200]}"
    finally:
        cli("destroy", "-f", str(document), "--yes", "-o", "json", expect=None)


@pytest.mark.deployment_shape
def test_cli_and_mcp_answer_and_follow_one_response(
    cli: Any, e2e_client: httpx.Client, e2e_base_url: str, tmp_path: Path,
) -> None:
    """Run the questionnaire model fixture with a Claude RuntimeProfile and two Session owners."""
    member_token = Path(os.environ["ASTRABOX_E2E_MEMBER_TOKEN_FILE"])
    name = f"cli-interactions-{uuid.uuid4().hex[:8]}"
    with ExitStack() as cleanup:
        agent = data(e2e_client.post("/api/v1/agents", json={
            "name": name,
            "model": "anthropic/claude-cli-flash",
            "runtime_profile_name": _agent_environment(cli)["name"],
            "prepared_capacity": 0,
        }))
        agent_url = f"/api/v1/agents/{agent['agent_id']}"
        cleanup.callback(e2e_client.delete, agent_url)
        sid = data(e2e_client.post(f"{agent_url}/conversations"))["session_id"]
        cleanup.callback(delete_session, e2e_client, sid)
        poll_until_ready(e2e_client, sid)
        session_url = f"/api/v1/sessions/{sid}"
        data(e2e_client.post(f"{session_url}/permission-mode", json={"permission_mode": "default"}))
        initial_seq = get_session(e2e_client, sid)["output_seq"]

        def mcp_request(method: str, **params: Any) -> dict[str, Any]:
            request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            return cli("mcp", "serve", stdin=json.dumps(request) + "\n").json()["result"]

        def mcp(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            return mcp_request("tools/call", name=name, arguments=arguments)

        def history() -> dict:
            return data(e2e_client.get(f"{session_url}/messages"))

        def user_messages(page: dict) -> list:
            return [message for message in page["messages"] if message["role"] == "user"]

        def forms(page: dict) -> dict:
            return {
                part["data"]["interaction_id"]: part["data"]
                for message in page["messages"]
                for part in message["parts"]
                if part["type"] == "data-interaction"
            }

        with _interrupt_stream_after_write(e2e_base_url, write_suffix="/inputs", stall=True) as endpoint:
            started = time.monotonic()
            stalled = cli(
                "run", name, "CLI_INTERACTION_FIRST. Ask four questions, then ask for confirmation.",
                "--session", sid, "--timeout", "6", "-o", "json",
                "--endpoint", endpoint, expect=EXIT_UNREACHABLE,
            ).json()
            elapsed = time.monotonic() - started
        assert 5 <= elapsed < 9, f"--timeout 6 returned after {elapsed:.2f}s"
        assert stalled["code"] == "SESSION_STREAM_TIMEOUT"
        assert stalled["session_id"] == sid and stalled["after_seq"] == initial_seq
        assert stalled["input_id"]

        stored = wait_for_pending_interaction(e2e_client, sid)
        assert stored
        iid, rid = stored["interaction_id"], stored["response_id"]
        recovered = answer_in_history(history()["messages"], stalled["input_id"])["id"]
        assert recovered == rid
        first = cli("follow", sid, recovered, "--after-seq", str(stalled["after_seq"]), "-o", "json").json()
        question = first["pending_interaction"]
        assert question["presentation"] == "form" and question["tool_name"] == "AskUserQuestion"
        assert question["interaction_id"] == iid
        assert first["response_id"] == rid and first["after_seq"] > initial_seq
        colors, shape, size, finish = question["questions"]
        answer = {"answers": [
            {"question_id": colors["id"], "option_labels": ["RED", "BLUE"]},
            {"question_id": shape["id"], "option_label": "SQUARE"},
            {"question_id": size["id"], "option_label": "LARGE"},
            {"question_id": finish["id"], "option_label": "MATTE"},
        ]}
        answer_file = tmp_path / "answer.json"
        answer_file.write_text(json.dumps(answer), encoding="utf-8")

        for _ in range(2):
            refusal = cli(
                "run", name, "RED and BLUE", "--session", sid, "--timeout", "6", "-o", "json",
                expect=EXIT_CONFLICT,
            ).json()
            assert refusal["code"] == "INTERACTION_PENDING"
            assert refusal["pending_interaction"]["interaction_id"] == iid
        mcp_refusal = mcp("astrabox_run", {"agent": name, "session_id": sid, "task": "RED and BLUE"})
        assert mcp_refusal["isError"] and mcp_refusal["structuredContent"]["code"] == "INTERACTION_PENDING"
        assert len(user_messages(history())) == 1
        assert get_session(e2e_client, sid)["held_inputs"] == []

        tools = {tool["name"] for tool in mcp_request("tools/list")["tools"]}
        assert {"astrabox_answer", "astrabox_follow"} <= tools
        answer_command = (
            "answer", sid, iid, "--file", str(answer_file), "-o", "json",
        )
        forbidden = cli(*answer_command, expect=EXIT_FAILED, token_file=member_token).json()
        assert forbidden["code"] == "SESSION_NOT_FOUND"
        other_owner = e2e_client.post(
            f"{session_url}/interactions/{iid}/answer", json={"answer": answer},
            headers={"Authorization": f"Bearer {member_token.read_text().strip()}"},
        )
        assert other_owner.status_code == 404 and other_owner.json()["code"] == "SESSION_NOT_FOUND"
        assert get_session(e2e_client, sid)["pending_interaction"]["interaction_id"] == iid

        with _interrupt_stream_after_write(e2e_base_url, write_suffix="/answer") as endpoint:
            dropped = cli(*answer_command, "--endpoint", endpoint, expect=EXIT_UNREACHABLE).json()
        assert dropped["session_id"] == sid and dropped["response_id"] == rid
        assert dropped["interaction_id"] == iid and dropped["answered"] is True
        assert dropped["after_seq"] >= first["after_seq"]
        follow = {"session_id": sid, "response_id": rid, "after_seq": dropped["after_seq"]}
        resumed = cli("follow", sid, rid, "--after-seq", str(follow["after_seq"]), "-o", "json").json()
        replay = mcp("astrabox_follow", follow)
        assert replay["isError"] is False and replay["structuredContent"] == resumed
        second = resumed["pending_interaction"]
        assert second["interaction_id"] != iid and resumed["response_id"] == rid
        assert cli(*answer_command, expect=EXIT_CONFLICT).json()["code"] == "INTERACTION_NOT_OPEN"
        assert get_session(e2e_client, sid)["pending_interaction"]["interaction_id"] == second["interaction_id"]
        second_answer = {"answers": [{"question_id": second["questions"][0]["id"], "option_label": "YES"}]}

        final_reply = mcp("astrabox_answer", {
            "session_id": sid, "interaction_id": second["interaction_id"],
            "after_seq": resumed["after_seq"], "answer": second_answer,
        })
        final = final_reply["structuredContent"]
        assert final_reply["isError"] is False and final["response_id"] == rid
        assert "CLI_QUESTION_DONE" in final["text"] and final["pending_interaction"] is None
        settled = wait_until_settled(e2e_client, sid)
        assert settled["last_response"]["response_id"] == rid
        assert settled["last_response"]["outcome"] == "completed"
        page = history()
        assert len(user_messages(page)) == 1
        assert settled["held_inputs"] == []
        recorded = forms(page)
        for recorded_id, supplied in ((iid, answer), (second["interaction_id"], second_answer)):
            assert recorded[recorded_id]["status"] == "answered"
            assert recorded[recorded_id]["answer"] == supplied

        fresh = cli(
            "run", name, "CLI_INTERACTION_CLOSE. Ask one more yes or no question.",
            "--session", sid, "--timeout", "35", "-o", "json",
        ).json()
        closed = fresh["pending_interaction"]
        assert fresh["response_id"] != rid and len(user_messages(history())) == 2
        data(e2e_client.post(f"{session_url}/interrupt"))
        wait_until_settled(e2e_client, sid)
        closed_file = tmp_path / "closed.json"
        closed_file.write_text(json.dumps({"answers": [
            {"question_id": closed["questions"][0]["id"], "option_label": "YES"},
        ]}), encoding="utf-8")
        rejected = cli(
            "answer", sid, closed["interaction_id"], "--file", str(closed_file), "-o", "json",
            expect=EXIT_CONFLICT,
        ).json()
        assert rejected["code"] == "INTERACTION_NOT_OPEN"
        closed_record = forms(history())[closed["interaction_id"]]
        assert closed_record["status"] in ("withdrawn", "expired") and "answer" not in closed_record
