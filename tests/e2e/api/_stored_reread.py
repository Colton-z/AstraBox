"""Re-read what a live test's Sessions stored, through the platform's own read paths.

A feature test observes its data while the runtime that produced it is still
attached. Reconnect, sandbox replacement, Recover and the child-run views read
the same data again from storage, through other code: a newly attached Claude
runtime client restores child identities from every stored transcript scope
(``ClaudeRuntimeClient._restore_children``), and the child-run views fold the
stored output and transcripts (``session_runtime/child_runs.py``). Stored data
the first path accepted and the second cannot read leaves the Session
``runtime_protocol_incompatible``, and Recover cannot clear it because every
retry reads the same data again.

``conftest._reap_or_keep_sandboxes`` runs :func:`stored_data_reread_failures`
for every Session a passing test handed to the reaper, before deleting it. The
reads are plain GETs, so the check adds a few requests per Session and no model
turn. It does not attach a new runtime client: that needs a frame from the
runtime, which an idle Session sends only for a new input.
``claude_forked_skill_reattach_test.py`` drives that path for the case known to
store data only a reattach reads.
"""

from __future__ import annotations

import httpx

#: The recovery reason a Session reader records when the runtime's data,
#: including stored child-run data it reads again on attach, is outside the
#: contract (``engine/runtime.py``).
RUNTIME_PROTOCOL_INCOMPATIBLE = "runtime_protocol_incompatible"
#: The API code a child-run view answers when it cannot fold stored child data
#: (``session_runtime/views.py::_projection_error``).
CHILD_RUN_PROJECTION_INVALID = "CHILD_RUN_PROJECTION_INVALID"
#: A Session that answers with one of these is not readable by this caller:
#: the test deleted it, or another user or deployment owns it.
_NOT_VISIBLE = frozenset({401, 403, 404})
_READ_TIMEOUT_S = 30.0


def _code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    return str(body.get("code") or "") if isinstance(body, dict) else ""


def _refusal(response: httpx.Response) -> str | None:
    """Why this read of stored data failed, or ``None`` if the read is not a failure.

    A projection refusal and a server error are failures. Any other status
    belongs to the route's own contract with the test that called it.
    """
    if response.status_code >= 500 or _code(response) == CHILD_RUN_PROJECTION_INVALID:
        return (
            f"{response.request.method} {response.request.url.path} -> "
            f"{response.status_code}: {response.text[:400]}"
        )
    return None


def _data(response: httpx.Response) -> dict:
    body = response.json()
    payload = body.get("data") if isinstance(body, dict) else None
    return payload if isinstance(payload, dict) else {}


def session_reread_failures(client: httpx.Client, session_id: str) -> list[str]:
    """Each way the stored data of one Session failed to read again; empty when it all reads.

    Reads the Session's detail, the newest page of its history, its child-run
    list and every listed child's messages. A Session ``client`` cannot see is
    skipped. Each message names the Session or the request path.
    """
    detail = client.get(f"/api/v1/sessions/{session_id}", timeout=_READ_TIMEOUT_S)
    if detail.status_code in _NOT_VISIBLE:
        return []
    if (refused := _refusal(detail)) is not None:
        return [refused]
    if detail.status_code != 200:
        return []
    failures: list[str] = []
    row = _data(detail)
    if row.get("recovery_reason") == RUNTIME_PROTOCOL_INCOMPATIBLE:
        failures.append(
            f"session {session_id} is {RUNTIME_PROTOCOL_INCOMPATIBLE} "
            f"(state={row.get('state')!r}, last_error={row.get('last_error')!r})"
        )
    history = client.get(
        f"/api/v1/sessions/{session_id}/messages",
        params={"limit": "50"},
        timeout=_READ_TIMEOUT_S,
    )
    if (refused := _refusal(history)) is not None:
        failures.append(refused)
    listed = client.get(f"/api/v1/sessions/{session_id}/child-runs", timeout=_READ_TIMEOUT_S)
    if (refused := _refusal(listed)) is not None:
        failures.append(refused)
        return failures
    if listed.status_code != 200:
        return failures
    children = _data(listed).get("child_runs")
    if not isinstance(children, list):
        failures.append(f"session {session_id} child-run list carries no child_runs: {listed.text[:400]}")
        return failures
    for child in children:
        child_run_id = str((child or {}).get("child_run_id") or "") if isinstance(child, dict) else ""
        if not child_run_id:
            failures.append(f"session {session_id} lists a child run without an id: {child!r}")
            continue
        messages = client.get(
            f"/api/v1/sessions/{session_id}/child-runs/{child_run_id}/messages",
            timeout=_READ_TIMEOUT_S,
        )
        if (refused := _refusal(messages)) is not None:
            failures.append(refused)
    return failures


def stored_data_reread_failures(client: httpx.Client, session_ids: list[str]) -> list[str]:
    """:func:`session_reread_failures` for each Session, as one report; empty when all read.

    A transport error is reported for its Session rather than raised, so one
    unreachable read does not hide the others.
    """
    failures: list[str] = []
    for session_id in session_ids:
        try:
            found = session_reread_failures(client, session_id)
        except httpx.HTTPError as exc:
            found = [f"session {session_id} could not be read again: {type(exc).__name__}: {exc}"]
        failures.extend(f"  {failure}" for failure in found)
    return failures
