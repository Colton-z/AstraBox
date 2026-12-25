"""A forked Skill's stored child transcript survives a reattached runtime.

Claude Code runs a Skill whose ``SKILL.md`` frontmatter says ``context: fork``
as an Agent of its own. Claude Code 2.1.330, the CLI
``containers/sandbox-claude-code/Dockerfile`` pins, writes that Agent's
``subagents/agent-<id>`` transcript with ``agent_metadata`` that names no
``toolUseId``, because no Agent tool call spawned it. The reply reads fine
while the runtime that produced it is attached. The stored scope is read again
when a new runtime client attaches: its first frame restores child identities
from every stored transcript scope (``ClaudeRuntimeClient._restore_children``).
A reader that refuses that scope marks the Session
``runtime_protocol_incompatible``, and Recover cannot clear it, because Recover
reads the same stored data again.

The scene: a forked project Skill is written into the conversation's workspace,
the Agent runs it, and the stored scope without ``toolUseId`` is observed. The
operator ``evict-runtime`` endpoint then drops the in-memory runtime, as
``test_evict_runtime.py`` does, so the follow-up attaches a new runtime client
that reads every stored scope again before its first frame.
"""

from __future__ import annotations

import json
import shlex
import time
import uuid

import httpx
import pytest

from tests.e2e.api import _sandbox_helpers as h
from tests.e2e.api._stored_reread import RUNTIME_PROTOCOL_INCOMPATIBLE, session_reread_failures

pytestmark = pytest.mark.e2e

_FORKED_SKILL = """---
name: {name}
description: Reports a fixed receipt. Use only when asked to run the {name} skill.
context: fork
---
Reply with exactly the text {receipt} and nothing else. Do not use any tool.
"""


def _forked_scopes(sid: str, receipt: str) -> dict[str, list[dict]]:
    """Stored ``subagents/agent-*`` scopes holding the Skill's text and metadata without ``toolUseId``."""
    scopes: dict[str, list[dict]] = {}
    for row in h.transcript_entries(sid):
        if str(row["subpath"]).startswith("subagents/agent-"):
            scopes.setdefault(str(row["subpath"]), []).append(row["entry"])
    return {
        subpath: entries
        for subpath, entries in scopes.items()
        if receipt in json.dumps(entries)
        and any(
            entry.get("type") == "agent_metadata" and not entry.get("toolUseId")
            for entry in entries
        )
    }


def test_a_forked_skill_session_answers_after_its_runtime_is_reattached(
    e2e_client: httpx.Client,
) -> None:
    """run a forked Skill -> its stored scope lacks toolUseId -> reattach -> the follow-up is answered."""
    if h.engine_kind() != "claude_code":
        pytest.skip("a forked Skill (`context: fork`) is a Claude Code Skill feature")
    client = e2e_client
    marker = uuid.uuid4().hex[:10]
    name = f"reread-fork-{marker}"
    receipt = f"FORK-RECEIPT-{marker}"
    sid = h.create_session(client, permission_mode=h.permission_mode("unattended"))["session_id"]
    try:
        h.poll_until_agent_ready(client, sid)

        # A project Skill in the working directory; Claude Code scans
        # .claude/skills/ at CLI startup, so /reload-skills below makes the
        # running CLI discover it. The receipt is only in the Skill's text, so
        # a stored Agent scope carrying it was given the Skill.
        skill_dir = h.workspace_path(client, sid, f".claude/skills/{name}")
        skill_file = f"{skill_dir}/SKILL.md"
        out, err, code, _ = h.run_terminal(
            client,
            sid,
            f"umask 022 && mkdir -p {shlex.quote(skill_dir)} && printf %s "
            f"{shlex.quote(_FORKED_SKILL.format(name=name, receipt=receipt))} > {shlex.quote(skill_file)}",
        )
        assert code == 0, (out, err, code)

        # Claude Code scans .claude/skills/ at CLI startup; reload so the running
        # CLI picks up the project Skill written into this workspace.
        reloaded = h.send_and_follow(client, sid, "/reload-skills", until="end")
        assert reloaded.error is None and reloaded.ended, (
            f"/reload-skills failed: {reloaded.error!r} {reloaded.finish_reason!r}"
        )

        ran = h.send_and_follow(
            client,
            sid,
            f'Call the Skill tool exactly once with skill="{name}"; it is a project Skill in '
            f".claude/skills/{name}. Then reply with exactly the text the Skill returned.",
            until="end",
        )
        assert ran.error is None and ran.ended, f"the Skill reply failed: {ran.error!r} {ran.finish_reason!r}"

        # The stored scope is the bug's input. Without it the reattach below
        # would read only data the reader always accepted.
        deadline = h.deadline_after(30)
        forked: dict[str, list[dict]] = {}
        while time.monotonic() < deadline and not forked:
            forked = _forked_scopes(sid, receipt)
            if not forked:
                time.sleep(1.0)
        assert forked, (
            "Scene incomplete: no stored subagents/agent-* scope carries the forked Skill with "
            f"agent_metadata lacking toolUseId; tools={ran.tool_names} text={ran.text[:300]!r} scopes="
            f"{sorted({str(row['subpath']) for row in h.transcript_entries(sid)})}"
        )
        settled = h.wait_until_settled(client, sid)
        before = session_reread_failures(client, sid)
        assert not before, before

        evicted = h.data(client.post(f"/api/v1/admin/sessions/{sid}/evict-runtime"))
        assert evicted.get("evicted") == sid, f"evict-runtime did not confirm the session: {evicted}"

        # The follow-up attaches a new runtime client, which restores child
        # identities from every stored scope, the forked one included.
        token = f"AFTER-REATTACH-{marker}"
        followed = h.send_and_follow(
            client,
            sid,
            f"Reply with only the word {token} and nothing else. Do not use any tool.",
            until="end",
        )
        detail = h.get_session(client, sid)
        assert detail.get("recovery_reason") != RUNTIME_PROTOCOL_INCOMPATIBLE, (
            f"the reattached runtime refused the stored child data: state={detail.get('state')!r} "
            f"last_error={detail.get('last_error')!r}"
        )
        assert followed.error is None and followed.finish_reason == "stop", (
            f"the follow-up after reattach failed: finish={followed.finish_reason!r} "
            f"error={followed.error!r} session={detail}"
        )
        assert token in followed.text, f"the follow-up was not answered: {followed.text!r}"

        after = h.wait_until_settled(client, sid)
        assert after.get("recovery_reason") is None, (
            f"the reattached Session carries a recovery reason: {after.get('recovery_reason')!r} "
            f"last_error={after.get('last_error')!r}"
        )
        assert after.get("sandbox_id") == settled.get("sandbox_id"), (
            f"the reattach moved the conversation off its box: {settled.get('sandbox_id')!r} -> "
            f"{after.get('sandbox_id')!r}"
        )
        reread = session_reread_failures(client, sid)
        assert not reread, reread
        print(json.dumps({"session_id": sid, "forked_scopes": sorted(forked), "passed": True}))
    finally:
        h.release_session(sid)
