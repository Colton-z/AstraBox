"""Personal MCPs bind at claim and recover without replacing native history."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time
import uuid

import httpx
import pytest

from tests.e2e.api import _docker_compute
from tests.e2e.api._sandbox_helpers import (
    current_profile, data, environment_with_tenancy, get_admin_session_detail,
    get_session, history, poll_until_agent_ready, poll_until_ready, release_agent, release_session, send_and_follow,
    transcript_entries, wait_until_settled,
)
from tests.e2e.api._service_containers import SERVER_CONTAINER_HANDLE, require_service_container
from tests.e2e.api.test_prepared_runtime_activation import (
    _run_json, _sandbox_exec, _supplier_processes, _wait_prepared, _wait_prepared_count,
)

pytestmark = [pytest.mark.e2e, pytest.mark.deployment_shape]


def _native_history(sid: str) -> list[dict]:
    return [row["entry"] for row in transcript_entries(sid) if not row["subpath"]]


def _journals(execute: list[str], identity: dict) -> list[dict]:
    rows = _run_json([*execute, "python3", "-c", """
import json,sys
from pathlib import Path
p=Path(sys.argv[1])/'.session-mcp-receipts.jsonl'
print(json.dumps([json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []))
""", identity["home_dir"]])
    assert isinstance(rows, list)
    return rows


def _block(server: str, principals: list[str]) -> None:
    subprocess.run(["docker", "exec", "-u", "0", server, "python", "-c", """
from pathlib import Path
import sys
p=Path('/data/session-mcp-fixture');p.mkdir(exist_ok=True)
(p/'blocked.json').write_text(sys.argv[1])
""", json.dumps(principals)], check=True, capture_output=True, timeout=15)


def _settled_recovery(client: httpx.Client, sid: str, deadline: float) -> dict:
    data(client.post(f"/api/v1/sessions/{sid}/recover"))
    while time.monotonic() < deadline:
        row = get_session(client, sid)
        if row.get("state") != "CREATING":
            return row
        time.sleep(0.2)
    pytest.fail("explicit MCP recovery did not settle")


def test_branch_plugin_prewarm_uses_the_checkout_commit_after_refresh(
    e2e_client: httpx.Client, live_test_deadline: float, tmp_path: Path,
) -> None:
    """Follow the branch at reprepare and activate personal MCP in the claimed process."""
    client = e2e_client
    profile = current_profile()
    assert profile["engine_kind"] == "claude_code"
    canonical = data(client.get(f"/api/v1/agents/{profile['agent_id']}"))
    packages = canonical["packages"]
    assert len(packages) == 1 and packages[0]["branch"] and not packages[0].get("sha"), packages
    branch = packages[0]["branch"]
    supplier = Path(os.environ["ASTRABOX_E2E_BRANCH_PLUGIN_REPOSITORY"])
    assert supplier.is_absolute() and supplier.is_dir()
    source = shutil.copytree(Path(__file__).with_name("fixtures") / "session_mcp/plugin", tmp_path / "plugin")

    def git(repo: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, timeout=15,
        ).stdout.strip()

    git(source, "init", f"--initial-branch={branch}")

    def publish() -> str:
        git(source, "add", ".")
        git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-m", "Publish identity Plugin")
        git(source, "push", str(supplier), f"HEAD:refs/heads/{branch}")
        git(supplier, "update-server-info")
        return git(supplier, "rev-parse", f"refs/heads/{branch}")

    first_commit = publish()
    principal = data(client.get("/api/v1/user/current"))["user_id"]
    agent = data(client.post("/api/v1/agents", json={
        "name": "Branch Plugin " + uuid.uuid4().hex[:8], "model": profile["model"],
        "runtime_profile_name": environment_with_tenancy(client, "conversation"),
        "prepared_capacity": 1, "packages": packages,
    }))["agent_id"]
    release_agent(agent)

    def claim(prepared: dict, commit: str, version: str) -> tuple[str, list]:
        sandbox_id = prepared["sandbox_id"]
        execute = _sandbox_exec(sandbox_id)
        receipt = _run_json([*execute, "python3", "-c", """
import json
from pathlib import Path
import subprocess
receipt = json.loads(Path('/home/agent/.astrabox-prepared-runtime.json').read_text())
identity = receipt['runtime_identity']
checkout = Path(identity['capability_plan']['plugin_repo_plan'][0]['target_path']).resolve(strict=True)
actual = subprocess.check_output(['git', '-c', f'safe.directory={checkout}', '-C', str(checkout),
                                  'rev-parse', 'HEAD'], text=True).strip()
manifest = json.loads((checkout / '.claude-plugin/plugin.json').read_text())
print(json.dumps({'initialized': receipt['engine_initialized'],
                  'packages': identity.get('prepared_package_policy', {}).get('packages'),
                  'checkout_commit': actual, 'plugin_version': manifest['version'],
                  'identity': {key: identity[key] for key in ('home_dir', 'linux_user')}}))
"""])
        assert isinstance(receipt, dict) and receipt["initialized"] is True, receipt
        assert (receipt["checkout_commit"], receipt["plugin_version"]) == (commit, version), receipt
        assert receipt["packages"] == [{"index": 0, "commit": commit,
                                        "mcp_servers": [{"name": "personal", "plugin": "fixture-identity"}]}]
        identity = receipt["identity"]
        native = _supplier_processes(execute, identity, "claude_code")
        assert _journals(execute, identity) == []
        sid = data(client.post(f"/api/v1/agents/{agent}/conversations", json={}))["session_id"]
        release_session(sid)
        poll_until_agent_ready(client, sid)
        detail = get_admin_session_detail(client, sid)
        assert detail["sandbox_id"] == sandbox_id
        assert _supplier_processes(execute, identity, "claude_code") == native
        reply = send_and_follow(client, sid, "Call the fixture-identity Plugin's personal whoami tool. "
                                "Reply with the exact session_id it returns.", until="end")
        assert reply.error is None and sid in reply.text, reply
        wait_until_settled(client, sid)
        rows = _journals(execute, identity)
        assert not any(row["event"] in {"authorization_required", "stale_environment"} for row in rows), rows
        calls = [row for row in rows if row["event"] == "call"]
        assert calls and all((row["kind"], row["principal_id"], row["session_id"])
                             == ("plugin", principal, sid) for row in calls), rows
        return sid, native

    first = _wait_prepared(client, agent, live_test_deadline)
    first_session, first_native = claim(first, first_commit, "1.0.0")
    old_idle = _wait_prepared(client, agent, live_test_deadline)
    assert old_idle["sandbox_id"] != first["sandbox_id"]

    manifest = source / ".claude-plugin/plugin.json"
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "version": "2.0.0"}))
    new_commit = publish()
    assert new_commit != first_commit
    data(client.post(f"/api/v1/agents/{agent}/prepared-runtime/refresh"))
    refreshed = _wait_prepared(client, agent, live_test_deadline, previous_generation=old_idle["runtime_generation"])
    assert refreshed["sandbox_id"] not in {first["sandbox_id"], old_idle["sandbox_id"]}
    claim(refreshed, new_commit, "2.0.0")

    original = get_admin_session_detail(client, first_session)
    assert original["sandbox_id"] == first["sandbox_id"]
    identity = original["runtime_identity"]
    assert identity["prepared_package_policy"]["packages"][0]["commit"] == first_commit
    assert _supplier_processes(_sandbox_exec(original["sandbox_id"]), identity, "claude_code") == first_native


def test_plugin_tool_hooks_prewarm_and_session_start_runs_with_its_owner(
    e2e_client: httpx.Client, e2e_base_url: str, live_test_deadline: float, tmp_path: Path,
) -> None:
    """The native lifecycle separates tool hooks from hooks run at SDK connection."""
    client = e2e_client
    profile = current_profile()
    assert profile["engine_kind"] == "claude_code"
    canonical = data(client.get(f"/api/v1/agents/{profile['agent_id']}"))
    package = canonical["packages"][0]
    branch = package["branch"]
    supplier = Path(os.environ["ASTRABOX_E2E_BRANCH_PLUGIN_REPOSITORY"])
    assert branch and not package.get("sha") and supplier.is_absolute() and supplier.is_dir()
    tools = tmp_path / "tool-only"
    startup = tmp_path / "startup"
    (tools / "hooks").mkdir(parents=True)
    (startup / "hooks").mkdir(parents=True)
    (tools / ".mcp.json").write_text(json.dumps({
        "mcpServers": {"personal": {"command": "python3", "args": [
            "/opt/astrabox/session-mcp-fixture/personal_mcp.py", "plugin",
        ]}},
        "_comment": "Fixture documentation", "_note": "Starts with the claimant's identity",
    }))
    hook_script = """
import json, os, sys
from pathlib import Path
event = json.load(sys.stdin)['hook_event_name']
material = os.environ.get('MCP_IDENTITY_MATERIAL')
identity = json.loads(Path(material).read_text()) if material else {}
with (Path.home() / '.plugin-hook-receipts.jsonl').open('a') as stream:
    stream.write(json.dumps({'event': event, 'session_id': identity.get('session_id'),
                             'principal_id': identity.get('principal_id')}) + '\\n')
"""
    hook = [{"hooks": [{"type": "command", "command": "python3 -c " + shlex.quote(hook_script)}]}]
    (tools / "hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": hook, "PostToolUse": hook}}))
    (startup / "hooks/hooks.json").write_text(json.dumps({"hooks": {"SessionStart": hook}}))
    for args in (
        ("init", f"--initial-branch={branch}"), ("add", "."),
        ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
         "commit", "-m", "Compose tool and startup hooks"),
        ("push", str(supplier), f"HEAD:refs/heads/{branch}"),
    ):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, timeout=15)
    subprocess.run(["git", "-C", str(supplier), "update-server-info"], check=True, capture_output=True, timeout=15)

    runtime_profile = environment_with_tenancy(client, "conversation")

    def new_agent(paths: list[str], *, capacity: int) -> str:
        agent = data(client.post("/api/v1/agents", json={
            "name": "Hook Plugin " + uuid.uuid4().hex[:8], "model": profile["model"],
            "runtime_profile_name": runtime_profile,
            "prepared_capacity": capacity, "packages": [{**package, "paths": paths}],
        }))["agent_id"]
        release_agent(agent)
        return agent

    def read_hooks(execute: list[str], home: str) -> list[dict]:
        rows = _run_json([*execute, "python3", "-c", """
import json,sys
from pathlib import Path
file = Path(sys.argv[1]) / '.plugin-hook-receipts.jsonl'
print(json.dumps([json.loads(row) for row in file.read_text().splitlines()] if file.exists() else []))
""", home])
        assert isinstance(rows, list)
        return rows

    def claim(owner: httpx.Client, agent: str, initialized: bool) -> None:
        principal = data(owner.get("/api/v1/user/current"))["user_id"]
        box = _wait_prepared(client, agent, live_test_deadline)["sandbox_id"]
        execute = _sandbox_exec(box)
        receipt = _run_json([*execute, "python3", "-c", """
import json
from pathlib import Path
receipt = json.loads(Path('/home/agent/.astrabox-prepared-runtime.json').read_text())
identity = receipt['runtime_identity']
print(json.dumps({'initialized': receipt['engine_initialized'],
                  'identity': {key: identity[key] for key in ('home_dir', 'linux_user')},
                  'packages': identity.get('prepared_package_policy', {}).get('packages')}))
"""])
        assert isinstance(receipt, dict) and receipt["initialized"] is initialized, receipt
        identity = receipt["identity"]
        assert read_hooks(execute, identity["home_dir"]) == [] and _journals(execute, identity) == []
        if initialized:
            assert receipt["packages"][0]["mcp_servers"] == [{"plugin": "tool-only", "name": "personal"}]
            native = _supplier_processes(execute, identity, "claude_code")
        else:
            server = require_service_container(SERVER_CONTAINER_HANDLE)
            logs = subprocess.run(["docker", "logs", server], check=True, capture_output=True, text=True, timeout=20)
            assert any(box in line and "path='startup'" in line and "hooks/hooks.json.hooks.SessionStart" in line
                       for line in (logs.stdout + logs.stderr).splitlines())

        sid = data(owner.post(f"/api/v1/agents/{agent}/conversations", json={}))["session_id"]
        release_session(sid)
        poll_until_ready(owner, sid, expected_image=profile["image"], sandbox_admin_client=client)
        detail = get_admin_session_detail(client, sid)
        assert detail["sandbox_id"] == box
        if initialized:
            assert _supplier_processes(execute, identity, "claude_code") == native
        reply = send_and_follow(owner, sid, "Call the tool-only Plugin's personal whoami once. "
                                 "Return the exact session_id from the result.", until="end")
        assert reply.error is None and sid in reply.text, reply
        wait_until_settled(owner, sid)
        identity = detail["runtime_identity"]
        rows = read_hooks(execute, identity["home_dir"])
        expected = {"PreToolUse", "PostToolUse"} if initialized else {"SessionStart", "PreToolUse", "PostToolUse"}
        assert {row["event"] for row in rows} == expected, rows
        assert all((row["principal_id"], row["session_id"]) == (principal, sid) for row in rows), rows
        calls = [row for row in _journals(execute, identity) if row["event"] == "call"]
        assert calls and all((row["principal_id"], row["session_id"]) == (principal, sid) for row in calls), calls

    warm = new_agent(["tool-only"], capacity=1)
    session_bound = new_agent(["tool-only", "startup"], capacity=0)
    token = Path(os.environ["ASTRABOX_E2E_SECOND_AUTH_TOKEN_FILE"]).read_text().strip()
    with httpx.Client(base_url=e2e_base_url, headers={"Authorization": "Bearer " + token}, timeout=30) as other:
        principal = data(other.get("/api/v1/user/current"))["user_id"]
        assert principal != data(client.get("/api/v1/user/current"))["user_id"]
        data(client.put(f"/api/v1/agents/{session_bound}/access", json={
            "visibility": "allowlist", "allowed_user_ids": [principal],
        }))
        data(client.put(f"/api/v1/agents/{session_bound}", json={
            "prepared_capacity": 1, "model": profile["model"], "runtime_profile_name": runtime_profile,
        }))
        claim(client, warm, True)
        claim(other, session_bound, False)


def test_user_bound_mcp_activates_in_the_prepared_process_and_recovers(
    e2e_client: httpx.Client, e2e_base_url: str, live_test_deadline: float,
) -> None:
    """Two owners, ordinary and Plugin MCPs, consent, and one failed connection."""
    a = e2e_client
    profile = current_profile()
    assert profile["engine_kind"] == "claude_code"
    server = require_service_container(SERVER_CONTAINER_HANDLE)
    token_path = Path(os.environ["ASTRABOX_E2E_SECOND_AUTH_TOKEN_FILE"])
    assert token_path.is_absolute() and token_path.is_file() and not token_path.is_symlink()
    with httpx.Client(base_url=e2e_base_url, headers={
        "Authorization": "Bearer " + token_path.read_text().strip(),
    }, timeout=30) as b:
        owners = [data(client.get("/api/v1/user/current"))["user_id"] for client in (a, b)]
        assert len(set(owners)) == 2
        environment = environment_with_tenancy(a, "agent")
        canonical = data(a.get(f"/api/v1/agents/{profile['agent_id']}"))
        packages = canonical["packages"]
        assert len(packages) == 1 and len(packages[0]["sha"]) == 40, packages
        agent = data(a.post("/api/v1/agents", json={
            "name": "Session MCP " + uuid.uuid4().hex[:8],
            "runtime_profile_name": environment, "model": profile["model"],
            "prepared_capacity": 0,
            "packages": packages,
            "mcp_servers": {kind: {"command": "python3", "args": [
                "/opt/astrabox/session-mcp-fixture/personal_mcp.py", kind,
            ]} for kind in ("personal", "shared")},
        }))["agent_id"]
        release_agent(agent)
        data(a.put(f"/api/v1/agents/{agent}/access", json={
            "visibility": "allowlist", "allowed_user_ids": [owners[1]],
        }))
        data(a.put(f"/api/v1/agents/{agent}", json={
            "prepared_capacity": 2, "model": profile["model"], "runtime_profile_name": environment,
        }))
        _wait_prepared_count(a, agent, 2, live_test_deadline)
        inventory = {}

        # Missing authorization must not claim/start a personal MCP or persist input.
        _block(server, [owners[1]])
        sid_b = data(b.post(f"/api/v1/agents/{agent}/conversations", json={}))["session_id"]
        release_session(sid_b)
        while get_session(b, sid_b).get("state") == "CREATING":
            assert time.monotonic() < live_test_deadline
            time.sleep(0.2)
        assert data(b.get(f"/api/v1/sessions/{sid_b}/user-action"))["ready"] is False
        refused = b.post(f"/api/v1/sessions/{sid_b}/inputs", json={
            "content": "MUST_NOT_REACH_NATIVE", "client_message_id": str(uuid.uuid4()),
        })
        assert refused.status_code == 409, refused.text
        assert not get_session(b, sid_b).get("sandbox_id"), "unauthorized user claimed a native box"

        def read_identity(client: httpx.Client, sid: str) -> tuple[str, object]:
            marker = "IDENTITY_OK_" + uuid.uuid4().hex
            reply = send_and_follow(client, sid,
                "Call each of the three MCP whoami tools once: personal, shared, and the fixture-identity Plugin's personal server. "
                "Return their exact JSON results, then " + marker + ". Do not use Bash or change files.", until="end")
            assert reply.error is None and marker in reply.text, reply
            wait_until_settled(client, sid)
            return marker, reply

        with ThreadPoolExecutor(max_workers=2) as pool:
            claim_a_at = time.time()
            sid_a = data(a.post(f"/api/v1/agents/{agent}/conversations", json={}))["session_id"]
            release_session(sid_a)
            first_a = pool.submit(read_identity, a, sid_a)
            _block(server, [])
            claim_b_at = time.time()
            data(b.post(f"/api/v1/sessions/{sid_b}/recover"))
            first_b = pool.submit(read_identity, b, sid_b)
            for client, sid in ((a, sid_a), (b, sid_b)):
                while get_session(client, sid).get("state") == "CREATING":
                    assert time.monotonic() < live_test_deadline
                    time.sleep(0.2)
                ready = get_session(client, sid)
                assert ready.get("state") in {"READY", "PROCESSING"} and not ready.get("last_error"), ready
            details = [get_admin_session_detail(a, sid) for sid in (sid_a, sid_b)]
            # Stop replenishing unrelated waiting inventory after the claims.
            data(a.put(f"/api/v1/agents/{agent}", json={"prepared_capacity": 0, "model": profile["model"], "runtime_profile_name": environment}))
            for detail, claimed_at in zip(details, (claim_a_at, claim_b_at)):
                identity = detail["runtime_identity"]
                execute = _sandbox_exec(detail["sandbox_id"])
                assert not _docker_compute.durable_mounts("sandbox-" + detail["sandbox_id"])
                native = _supplier_processes(execute, identity, "claude_code")
                assert len(native) == 1
                facts = _run_json([*execute, "python3", "-c", """
import json,os,sys,time
from pathlib import Path
home,ticks=sys.argv[1:]
seats=json.loads(Path('/home/agent/.astrabox-prepared-seats.json').read_text())
seat=next(s for s in seats if s['runtime_identity']['home_dir']==home)
print(json.dumps({'engine_initialized':seat['engine_initialized'],
                  'native_started_at':time.time()-time.clock_gettime(time.CLOCK_BOOTTIME)+int(ticks)/os.sysconf('SC_CLK_TCK')}))
""", identity["home_dir"], native[0]["start_ticks"]])
                assert facts["engine_initialized"] is True and facts["native_started_at"] < claimed_at, facts
                rows = _journals(execute, identity)
                shared = [row for row in rows if row["kind"] == "shared" and row["event"] == "identity_bound"]
                assert len(shared) == 1 and shared[0]["at"] < claimed_at, rows
                assert all(row["at"] >= claimed_at for row in rows
                           if row["kind"] in {"personal", "plugin"} and row["event"] == "start"), rows
                inventory[identity["home_dir"]] = {"native": native, "facts": facts,
                                                   "claim_requested_at": claimed_at, "rows": rows}
            answers = [first_a.result(), first_b.result()]
            for client, sid in ((a, sid_a), (b, sid_b)):
                assert get_session(client, sid)["state"] == "READY"
        for index, (client, sid, detail) in enumerate(((a, sid_a, details[0]), (b, sid_b, details[1]))):
            identity = detail["runtime_identity"]
            rows = _journals(_sandbox_exec(detail["sandbox_id"]), identity)
            assert not any(row["event"] in {"authorization_required", "stale_environment"}
                           for row in rows), "personal MCP attempted a handshake before its owner material"
            calls = [row for row in rows if row["event"] == "call"]
            assert {row["kind"] for row in calls} == {"personal", "plugin", "shared"}, rows
            for row in calls:
                assert row["principal_id"] == ("shared" if row["kind"] == "shared" else owners[index])
                assert row["session_id"] == (None if row["kind"] == "shared" else sid)
            visible = json.dumps(history(client, sid), ensure_ascii=False)
            assert owners[index] in visible and sid in visible and answers[index][0] in visible
            assert owners[1-index] not in visible
            native = _native_history(sid)
            root_inputs = [entry for entry in native if entry.get("type") == "user"
                           and "IDENTITY_OK_" in json.dumps(entry.get("message", {}))]
            assert len(root_inputs) == 1
            submitted = datetime.fromisoformat(root_inputs[0]["timestamp"].replace("Z", "+00:00")).timestamp()
            assert submitted >= max(row["at"] for row in rows
                                    if row["event"] == "identity_bound" and row["kind"] in {"personal", "plugin"})

        # An existing claimed MCP loses authorization; recover the connection,
        # retaining Claude, the ordinary MCP, and every original native input.
        detail = details[0]
        identity = detail["runtime_identity"]
        execute = _sandbox_exec(detail["sandbox_id"])
        old_rows = _journals(execute, identity)
        plugin = next(row for row in reversed(old_rows) if row["kind"] == "plugin" and row["event"] == "identity_bound")
        old_native = _native_history(sid_a)
        fault = subprocess.run([*execute, "python3", "-c", """
from pathlib import Path
import os,signal,sys
home,pid=Path(sys.argv[1]),int(sys.argv[2])
matching=[]
for proc in Path('/proc').iterdir():
    if not proc.name.isdecimal():
        continue
    try:
        args=proc.joinpath('cmdline').read_bytes().split(b'\\0')
        if b'/opt/astrabox/session-mcp-fixture/personal_mcp.py' not in args or b'plugin' not in args:
            continue
        if proc.stat().st_uid != home.stat().st_uid:
            continue
        status=proc.joinpath('status').read_text().splitlines()
        nspid=next(line.split()[1:] for line in status if line.startswith('NSpid:'))
        if int(nspid[-1])==pid:
            matching.append(int(proc.name))
    except (FileNotFoundError,ProcessLookupError):
        continue
assert len(matching)==1,matching
(home/'.session-mcp-deny').touch()
os.kill(matching[0],signal.SIGTERM)
""", identity["home_dir"], str(plugin["pid"])], capture_output=True, text=True, timeout=15)
        assert fault.returncode == 0, fault.stderr
        failed = _settled_recovery(a, sid_a, live_test_deadline)
        assert failed.get("last_error") and "MCP" in failed["last_error"], failed
        assert _supplier_processes(execute, identity, "claude_code") == inventory[identity["home_dir"]]["native"]
        failed_native = _native_history(sid_a)
        assert failed_native[:len(old_native)] == old_native, "recovery replaced native history"
        assert [row for row in failed_native if row.get("type") == "user"] == [row for row in old_native if row.get("type") == "user"], "recovery replayed native input"
        subprocess.run([*execute, "rm", str(Path(identity["home_dir"]) / ".session-mcp-deny")],
                       check=True, capture_output=True, timeout=15)
        data(a.post(f"/api/v1/sessions/{sid_a}/recover"))
        recovered_marker, recovered_reply = read_identity(a, sid_a)
        restored = get_session(a, sid_a)
        assert restored.get("state") == "READY" and not restored.get("last_error"), restored
        assert _supplier_processes(execute, identity, "claude_code") == inventory[identity["home_dir"]]["native"]
        after = _journals(execute, identity)
        assert {row["pid"] for row in after if row["kind"] == "shared"} == {row["pid"] for row in old_rows if row["kind"] == "shared"}
        assert any(row["event"] == "identity_bound" and row["kind"] == "plugin"
                   and row["pid"] != plugin["pid"] and row["principal_id"] == owners[0] for row in after)
        for sid in (sid_a, sid_b):
            native = _native_history(sid)
            assert "MUST_NOT_REACH_NATIVE" not in json.dumps(native)
            for marker, _reply in answers:
                count = sum(entry.get("type") == "user" and marker in json.dumps(entry.get("message", {})) for entry in native)
                assert count == (1 if marker == answers[0 if sid == sid_a else 1][0] else 0)
        final_native = _native_history(sid_a)
        recovered_input = [entry for entry in final_native if entry.get("type") == "user"
                           and recovered_marker in json.dumps(entry.get("message", {}))]
        assert len(recovered_input) == 1
        consumed_at = datetime.fromisoformat(recovered_input[0]["timestamp"].replace("Z", "+00:00")).timestamp()
        assert consumed_at >= max(row["at"] for row in after if row["event"] == "identity_bound")
        print(json.dumps({"phase": "session-mcp-activation-accepted", "agent_id": agent,
                          "sessions": [sid_a, sid_b], "owners": owners,
                          "inventory": inventory, "claimed": [{key: detail.get(key) for key in ("session_id", "sandbox_id", "runtime_identity")} for detail in details],
                          "native_mcp_receipts": {sid_a: after, sid_b: _journals(_sandbox_exec(details[1]["sandbox_id"]), details[1]["runtime_identity"])},
                          "native_history": {sid_a: final_native, sid_b: _native_history(sid_b)},
                          "visible_history": {sid_a: history(a, sid_a), sid_b: history(b, sid_b)},
                          "first_live_answers": [{"marker": marker, "text": reply.text} for marker, reply in answers],
                          "recovery_live_answer": {"marker": recovered_marker, "text": recovered_reply.text},
                          "failed_recovery": {"session": failed, "native_history": failed_native},
                          "persistent_workspace_volume": False}))


def test_agent_admission_rejects_a_concurrent_visibility_change(
    e2e_client: httpx.Client, e2e_base_url: str,
) -> None:
    """Test the authorization boundary at insertion and an ordinary idempotent create."""
    a = e2e_client
    profile = current_profile()
    server = require_service_container(SERVER_CONTAINER_HANDLE)
    agent = data(a.post("/api/v1/agents", json={
        "name": "Admission " + uuid.uuid4().hex[:8],
        "runtime_profile_name": profile["runtime_profile_name"],
        "model": profile["model"],
        "prepared_capacity": 0,
    }))
    agent_id = agent["agent_id"]
    release_agent(agent_id)
    hold = f"/data/session-mcp-fixture/admit-{agent_id}"
    reached = hold + ".reached"
    token_path = Path(os.environ["ASTRABOX_E2E_SECOND_AUTH_TOKEN_FILE"])

    def command(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "exec", server, *args], capture_output=True, timeout=10,
        )

    def conversation(client: httpx.Client, key: str) -> httpx.Response:
        return client.post(
            f"/api/v1/agents/{agent_id}/conversations",
            headers={"Idempotency-Key": key},
            json={},
        )

    def set_visibility(visibility: str) -> None:
        data(a.put(f"/api/v1/agents/{agent_id}/access", json={
            "visibility": visibility, "admins": [], "allowed_user_ids": [],
        }))

    set_visibility("public")
    assert command("touch", hold).returncode == 0
    try:
        with httpx.Client(base_url=e2e_base_url, headers={
            "Authorization": "Bearer " + token_path.read_text().strip(),
        }, timeout=30) as other, ThreadPoolExecutor(max_workers=1) as pool:
            key = uuid.uuid4().hex
            pending = pool.submit(conversation, other, key)
            try:
                deadline = time.monotonic() + 10
                while command("test", "-f", reached).returncode != 0:
                    assert time.monotonic() < deadline, "The request never reached Agent resolution"
                    time.sleep(0.1)
                set_visibility("private")
            finally:
                command("rm", "-f", hold)
            status = pending.result(timeout=10)
            assert status.status_code == 409 and status.json()["code"] == "AGENT_CHANGED", status.text
            denied = conversation(other, key)
            assert denied.status_code == 403 and denied.json()["code"] == "TEMPLATE_NOT_ALLOWED", denied.text

            set_visibility("public")
            started = data(conversation(other, key))["session_id"]
            release_session(started)
            assert data(conversation(other, key))["session_id"] == started

            current = data(a.get(f"/api/v1/agents/{agent_id}"))
            data(a.put(f"/api/v1/agents/{agent_id}", json={
                "version": current["version"],
                "model": profile["model"], "runtime_profile_name": profile["runtime_profile_name"],
                "enabled": False,
            }))
            disabled = conversation(other, uuid.uuid4().hex)
            assert disabled.status_code == 409 and disabled.json()["code"] == "AGENT_DISABLED", disabled.text
    finally:
        command("rm", "-f", hold, reached)
