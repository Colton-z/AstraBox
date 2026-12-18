"""Channel spine persistence: inbound work items, conversations, subscriptions and deliveries.

The tables are declared in :mod:`astrabox.persistence.sql.models.channels`;
the contract they serve is ``docs/channel-spine.md``. Every record belongs to
one binding (a Deployment) and is deleted with it, and every compare-and-set
below uses a conditional statement; row readbacks retain the write lock in
that statement's transaction.

* ``channel_inbound``: one record per platform message. It is the message's
  dedup identity, ``(deployment_id, dedup_key)``, and its recoverable unit of
  work: it holds the whole admitted input, so sending the message into its
  conversation never depends on the source redelivering. The ingress classifies an inbound before
  writing it, so a record is created in the state it belongs in::

      (absent) ─refused──────────────► IGNORED      (terminal)
      (absent) ─context only─────────► OBSERVED ─admitting signal─┐
      (absent) ─authorization────────► AUTHORIZED ─observation────┤
                     │                     └─wait expires─► DEAD │
      (absent) ─admitted message─────► RECEIVED ◄────────────────┘
                                          │
                                   begin_dispatch
                                          ▼
                                     DISPATCHING ─exhausted─► DEAD  (terminal)
                                          │
                              sent, or answered a question
                                          ▼
                                       SETTLED                      (terminal)

  OBSERVED and AUTHORIZED records are never driven or recovered: only the
  promotion to RECEIVED, at most once per record, sends one. A live
  item is held by ``owner_token`` under a monotonic ``generation`` with a
  renewable lease. The holder's writes match its owner token and generation,
  so a worker whose lease was taken changes nothing. Admission, promotion,
  steal, recovery and authorization expiry match the state and generation
  they read; they take or need no owner. Marking explicit attention and
  recording a recall are write-once marks with no fence. Failure paths never
  delete: they return the item to RECEIVED with a retry watermark or end it
  DEAD with evidence. An admitted message's input is never replaced.
* ``channel_conversations`` maps a binding's conversation, per execution
  account, to its Session; ``channel_conversation_locks`` holds the renewable
  lease that serializes the conversation's drives.
* ``channel_output_subscriptions``: one destination per binding and Session,
  with the Session output position through which its replies became
  deliveries. Delivery records are written before that position moves.
* ``channel_outbox``: one delivery per binding, Session and reply, bound to
  the exact reply it reports: ``PENDING → SENDING → DELIVERED | DEAD`` under a
  fenced lease. A final-text reply's row is not due until the reply is
  complete. A failed attempt waits out a persistent backoff and the row dies
  once its retries are spent.
* ``channel_aliases`` maps platform messages the spine delivered to their
  conversation; ``channel_interactions`` and ``channel_interaction_answers``
  keep the questions a binding showed and their answers so far.
* ``channel_account_links``: the account a participant of a linked binding
  runs as.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import (
    and_,
    case,
    delete,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
    true as sql_true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by as pg_aggregate_order_by, insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql import ColumnElement, Select

from astrabox.config.settings import get_settings, validate_environment_name
from astrabox.persistence.sql import (
    autocommit,
    execute,
    fetch_all,
    fetch_one,
    fetch_value,
    from_iso,
    to_iso,
    transaction,
)
from astrabox.persistence.sql.statements import (
    TimestampAfter,
    insert_if_absent,
    insert_if_absent_primary_key,
    upsert_primary_key,
)
from astrabox.persistence.sql.models.channels import (
    ChannelAccountLink,
    ChannelAlias,
    ChannelConversation,
    ChannelConversationLock,
    ChannelInbound,
    ChannelInteraction,
    ChannelInteractionAnswer,
    ChannelOutbox,
    ChannelOutputSubscription,
)
from astrabox.persistence.sql.models.deployments import Deployment
from astrabox.persistence.sql.models.sessions import (
    Session, SessionInput, SessionInteraction, SessionOutput, SessionResponse, SessionResponseInput,
)

_INBOUND = ChannelInbound.__table__
_CONVERSATIONS = ChannelConversation.__table__
_LOCKS = ChannelConversationLock.__table__
_SUBSCRIPTIONS = ChannelOutputSubscription.__table__
_OUTBOX = ChannelOutbox.__table__
_ALIASES = ChannelAlias.__table__
_INTERACTIONS = ChannelInteraction.__table__
_ANSWERS = ChannelInteractionAnswer.__table__
_LINKS = ChannelAccountLink.__table__
_DEPLOYMENTS = Deployment.__table__
_SESSIONS = Session.__table__
_SESSION_INPUTS = SessionInput.__table__
_SESSION_RESPONSES = SessionResponse.__table__
_RESPONSE_INPUTS = SessionResponseInput.__table__
_SESSION_OUTPUT = SessionOutput.__table__
_SESSION_INTERACTIONS = SessionInteraction.__table__

# A question a channel showed: OPEN while it can still be answered there;
# ANSWERED once the engine accepted the participant's answer; CLOSED when the
# interaction ended any other way (superseded, answered elsewhere, expired).
INTERACTION_OPEN = "OPEN"
INTERACTION_ANSWERED = "ANSWERED"
INTERACTION_CLOSED = "CLOSED"

# Inbound work item states (see the module docstring for the machine).
INBOUND_RECEIVED = "RECEIVED"
INBOUND_DISPATCHING = "DISPATCHING"
INBOUND_SETTLED = "SETTLED"
INBOUND_IGNORED = "IGNORED"
INBOUND_DEAD = "DEAD"
#: Recorded as retained context, not admitted to run: an observation, or a
#: message the binding's attention policy did not address.
INBOUND_OBSERVED = "OBSERVED"
#: Admitted to run by an authorization whose observation has not arrived.
INBOUND_AUTHORIZED = "AUTHORIZED"

_INBOUND_LIVE_STATES = (INBOUND_RECEIVED, INBOUND_DISPATCHING)
_INBOUND_UNADMITTED_STATES = (INBOUND_OBSERVED, INBOUND_AUTHORIZED)
_INBOUND_CLAIM_STATES = (
    INBOUND_RECEIVED, INBOUND_OBSERVED, INBOUND_AUTHORIZED, INBOUND_IGNORED,
)

#: How long an authorization waits for the observation that carries its
#: message before it dies with evidence. An authorization arrives on a
#: platform's trigger feed and its message on a separate context feed; one day
#: covers a context feed that is down for hours, and a message older than that
#: is answered by asking again rather than late.
_AUTHORIZATION_WAIT_SECONDS = 24 * 3600.0


#: The drive path's longest bounded stretch with nobody renewing its lease
#: when the renewal heartbeat stalls: the response judge (30s) and the
#: conversation-lock wait (120s), with margin. The lease TTL floor exceeds it,
#: so a slow but live worker's item is not taken over mid-wait; the renew
#: fence before the message is sent makes a takeover safe but wasteful.
_INBOUND_LEASE_FLOOR_SECONDS = 300.0

#: How often a drive renews its item lease and its conversation lock. Every
#: lease below outlives several renewals, so only a holder that stopped
#: running loses one.
LEASE_RENEW_SECONDS = 60.0


def _inbound_lease_seconds() -> float:
    """Work-item lease TTL.

    A live worker renews the lease every :data:`LEASE_RENEW_SECONDS` while it
    drives the item, and again at the fences before it sends the message; an
    item whose lease lapses is driven again by the reconciler.
    """
    try:
        return max(
            _INBOUND_LEASE_FLOOR_SECONDS,
            float(os.getenv("ASTRABOX_CHANNEL_CLAIM_STALE_SECONDS", "900")),
        )
    except ValueError:
        return 900.0


# Claim outcomes returned to the ingress spine.
CLAIM_OUTCOME_CLAIMED = "claimed"          # dispatch this message (caller owns it)
CLAIM_OUTCOME_DUPLICATE = "duplicate"      # already settled — ack the winner
CLAIM_OUTCOME_IN_PROGRESS = "in_progress"  # a live owner holds it — ack, no dispatch
CLAIM_OUTCOME_IGNORED = "ignored"          # terminally refused or classified away
CLAIM_OUTCOME_OBSERVED = "observed"        # held as context, not admitted to run
CLAIM_OUTCOME_AUTHORIZED = "authorized"    # admitted, waiting for its observation

#: The outcome of a claim whose statement wrote the record, by its new state.
_WRITTEN_OUTCOMES = {
    INBOUND_RECEIVED: CLAIM_OUTCOME_CLAIMED,
    INBOUND_OBSERVED: CLAIM_OUTCOME_OBSERVED,
    INBOUND_AUTHORIZED: CLAIM_OUTCOME_AUTHORIZED,
    INBOUND_IGNORED: CLAIM_OUTCOME_IGNORED,
}

ChannelReplyMode = Literal["direct", "explicit", "recalled"]
CHANNEL_GROUP_REPLY = "group_reply"
CHANNEL_RECALL_SOURCE = "channel_recall"

OUTBOX_PENDING = "PENDING"
OUTBOX_SENDING = "SENDING"
OUTBOX_DELIVERED = "DELIVERED"
OUTBOX_DEAD = "DEAD"
#: A deliverer holds the lease for one attempt: one provider call for a
#: final-text reply, or a streaming session that renews it on every poll. A
#: lapsed lease therefore means the deliverer stopped, and the sweep delivers
#: the row again.
_OUTBOX_LEASE_SECONDS = 300.0

#: How long a conversation lock outlives its last renewal. The holding drive
#: renews it every :data:`LEASE_RENEW_SECONDS`, so it lapses only once its
#: holder stopped; the conversation's next drive then waits at most this long.
_CONVERSATION_LOCK_SECONDS = 300.0

#: How many retained messages a turn quotes as context: the most recent ones
#: no earlier turn consumed. Older ones are consumed with them, so a later turn
#: never quotes a message older than one already quoted.
CONTEXT_WINDOW_MESSAGES = 50

#: The admitted input's columns, by the payload keys services read and write.
_PAYLOAD_FIELDS = (
    "content", "reply_text", "attachments", "action", "conversation_key", "conversation",
    "reply_context", "reference", "participant", "provider_ignore_reason",
    "creator_user_id", "execution_user_id", "execution_mode", "retain_context",
    "message_timestamp", "binding_revision", "prompt_prefix", "selection",
    "selection_reason", "participated", "explicit_attention", "channel_prompt_template",
)
_TEXT_PAYLOAD_FIELDS = ("content", "creator_user_id", "execution_user_id", "prompt_prefix")


def new_owner_token() -> str:
    return uuid.uuid4().hex


def _ended_channel_question() -> ColumnElement[bool]:
    """A runtime-ended question without an answer being handed over by this channel."""
    i, native = _INTERACTIONS.c, _SESSION_INTERACTIONS.c
    return select(native.interaction_id).where(
        native.session_id == i.session_id,
        native.interaction_id == i.interaction_id,
        or_(
            native.status.in_(["withdrawn", "expired"]),
            and_(native.status == "answered", i.answering_item.is_(None)),
        ),
    ).exists()


def _const(value: str) -> ColumnElement[str]:
    """A constant written into the SQL text rather than bound.

    A partial index applies only to a plan that can prove its predicate; a
    cached generic plan cannot see a bound value, so the constants that select
    a partial index are written into the statement.
    """
    return literal(value, literal_execute=True)


def _states(*names: str) -> list[ColumnElement[str]]:
    return [_const(name) for name in names]


def _instant(now: float | None) -> ColumnElement[datetime]:
    """``now`` in epoch seconds, or the database's clock when ``None``."""
    if now is None:
        return func.now()
    return literal(datetime.fromtimestamp(now, tz=timezone.utc), _INBOUND.c.lease_expires_at.type)


def _after(now: float | None, seconds: float) -> ColumnElement[datetime]:
    return TimestampAfter(_instant(now), seconds)


def _times(row: dict[str, Any], *names: str) -> dict[str, Any]:
    return {**row, **{name: to_iso(row[name]) for name in names}}


_FALLBACK = object()


def _pg_col_expr(table: Any, name: str, value: Any) -> ColumnElement[Any]:
    if isinstance(value, ColumnElement):
        return value
    return literal(value, table.c[name].type)


# ── row views ────────────────────────────────────────────────────────────────


def _payload_columns(payload: dict[str, Any]) -> dict[str, Any]:
    """Column values for an admitted input; a key no column holds is refused."""
    unknown = set(payload) - set(_PAYLOAD_FIELDS) - {"response_policy"}
    if unknown:
        raise ValueError(f"not an inbound payload field: {sorted(unknown)}")
    values = {field: payload.get(field) for field in _PAYLOAD_FIELDS}
    for field in _TEXT_PAYLOAD_FIELDS:
        values[field] = str(values[field] or "")
    values["retain_context"] = bool(values["retain_context"])
    values["explicit_attention"] = bool(values["explicit_attention"])
    policy = payload.get("response_policy") or {}
    values["response_policy_mode"] = policy.get("mode")
    values["response_instruction"] = policy.get("instruction")
    return values


def _inbound_view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """An inbound record as the spine reads it; the admitted input is ``payload``."""
    if row is None:
        return None
    payload = {field: row[field] for field in _PAYLOAD_FIELDS}
    payload["response_policy"] = (
        {"mode": row["response_policy_mode"], "instruction": row["response_instruction"] or ""}
        if row["response_policy_mode"]
        else None
    )
    return {
        "item_id": row["item_id"],
        "deployment_id": row["deployment_id"],
        "dedup_key": row["dedup_key"],
        "channel_name": row["channel_name"],
        **(
            {"assistant_id": row["assistant_id"]}
            if row["assistant_id"]
            else {"agent_id": row["agent_id"]}
        ),
        "payload": payload,
        "state": row["state"],
        "owner_token": row["owner_token"],
        "generation": int(row["generation"]),
        "lease_expires_at": to_iso(row["lease_expires_at"]),
        "authorization_expires_at": to_iso(row["authorization_expires_at"]),
        "attempts": int(row["attempts"]),
        "last_error": row["last_error"],
        "ignored_reason": row["ignored_reason"],
        "session_id": row["session_id"],
        "resolved_conversation_key": row["resolved_conversation_key"],
        "judgment": (
            {
                "respond": row["judgment_respond"],
                "reason": row["judgment_reason"],
                "judge": row["judgment_judge"],
                "judged_at": to_iso(row["judged_at"]),
            }
            if row["judged_at"] is not None
            else None
        ),
        "explicit_attention": bool(row["explicit_attention"]),
        "answer_ref": row["answer_ref"],
        "answer_question_index": row["answer_question_index"],
        "recall": (
            {"event_id": row["recall_event_id"], "timestamp": row["recall_timestamp"]}
            if row["recall_event_id"]
            else None
        ),
        "frozen_input": (
            {
                "content": row["frozen_content"],
                "context_item_ids": list(row["frozen_context_ids"] or []),
            }
            if row["frozen_content"] is not None
            else None
        ),
        "context_excluded": bool(row["context_excluded"]),
        "context_submitted": bool(row["context_submitted"]),
        "created_at": to_iso(row["created_at"]),
        "updated_at": to_iso(row["updated_at"]),
    }


def _views(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [view for view in map(_inbound_view, rows) if view is not None]


def _outbox_view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    view = _times(row, "lease_expires_at", "next_attempt_at", "created_at", "updated_at")
    view["delivery_aliases"] = list(row["delivery_aliases"] or [])
    return view


def _alias_view(row: dict[str, Any] | None) -> dict[str, Any] | None:
    return None if row is None else _times(row, "created_at")


def _owned(item_id: str, owner_token: str, generation: int, *states: str) -> ColumnElement[bool]:
    """The fence of the worker holding a live item at ``generation``."""
    c = _INBOUND.c
    return and_(
        c.item_id == item_id,
        c.state.in_(_states(*(states or _INBOUND_LIVE_STATES))),
        c.owner_token == owner_token,
        c.generation == int(generation),
    )


def _leased(outbox_id: str, owner: str, generation: int) -> ColumnElement[bool]:
    """The fence of the deliverer holding an outbox row's lease at ``generation``."""
    c = _OUTBOX.c
    return and_(
        c.outbox_id == outbox_id,
        c.state == _const(OUTBOX_SENDING),
        c.lease_owner == owner,
        c.lease_generation == int(generation),
    )


def _outbox_due(now: float | None) -> ColumnElement[bool]:
    """A row that is due: PENDING past its backoff, or SENDING with a lapsed lease."""
    c = _OUTBOX.c
    return or_(
        and_(c.state == _const(OUTBOX_PENDING), c.next_attempt_at <= _instant(now)),
        and_(c.state == _const(OUTBOX_SENDING), c.lease_expires_at <= _instant(now)),
    )


def _outbox_head() -> ColumnElement[bool]:
    """No earlier reply of the row's Session to the same binding is undelivered.

    A Session's replies reach a binding in order, so a later reply waits for
    an earlier one to be delivered or to die.
    """
    earlier = _OUTBOX.alias("earlier")
    return ~exists().where(
        earlier.c.deployment_id == _OUTBOX.c.deployment_id,
        earlier.c.session_id == _OUTBOX.c.session_id,
        earlier.c.state.in_(_states(OUTBOX_PENDING, OUTBOX_SENDING)),
        earlier.c.response_seq < _OUTBOX.c.response_seq,
    )


async def _end_subscription(conn: AsyncConnection, deployment_id: str, session_id: str) -> None:
    """Remove a subscription and the rows of its replies that have not completed.

    A final-text reply's row waits, with no due time, for its reply's
    ``finish``, which only the subscription's projection records. Once the
    subscription is gone nothing would complete or remove that row, and it
    would hold back every later reply of the Session to the binding.
    """
    await conn.execute(delete(_SUBSCRIPTIONS).where(
        _SUBSCRIPTIONS.c.deployment_id == deployment_id,
        _SUBSCRIPTIONS.c.session_id == session_id,
    ))
    o = _OUTBOX.c
    await conn.execute(delete(_OUTBOX).where(
        o.deployment_id == deployment_id,
        o.session_id == session_id,
        o.state == _const(OUTBOX_PENDING),
        o.next_attempt_at.is_(None),
    ))


_CONTEXT_COLUMNS = (
    _INBOUND.c.item_id, _INBOUND.c.dedup_key, _INBOUND.c.message_timestamp, _INBOUND.c.participant,
    _INBOUND.c.reply_text, _INBOUND.c.recall_event_id, _INBOUND.c.recall_timestamp, _INBOUND.c.attachments,
)


def _context_entry(row: dict[str, Any]) -> dict[str, Any]:
    """Quote the participant's own words once, or only a withdrawal marker."""
    entry = {
        "item_id": row["item_id"],
        "message_id": row["dedup_key"],
        "timestamp": row["message_timestamp"],
        "participant": row["participant"],
        "content": row["reply_text"],
    }
    if row["recall_event_id"] is not None:
        entry["recall"] = {"event_id": row["recall_event_id"], "timestamp": row["recall_timestamp"]}
        entry["content"] = f"[该消息已于 {row['recall_timestamp']} 被撤回]"
    elif row["attachments"]:
        entry["attachments"] = row["attachments"]
    return entry


def _context_candidates(
    deployment_id: str, conversation: str, binding_revision: str,
) -> list[ColumnElement[bool]]:
    """Retained messages of one conversation and binding revision not yet consumed."""
    c = _INBOUND.c
    return [
        c.deployment_id == deployment_id,
        c.conversation == conversation,
        c.binding_revision == binding_revision,
        c.retain_context,
        ~c.context_submitted,
        ~c.context_excluded,
        c.provider_ignore_reason.is_(None),
    ]


class ChannelRepository:
    """Inbound work items, conversations, subscriptions, deliveries and their marks."""

    def __init__(self, *, environment_name: str | None = None) -> None:
        self.environment_name = validate_environment_name(
            get_settings().environment_name if environment_name is None else environment_name
        )

    def _owned_deployments(self) -> Select[Any]:
        return select(_DEPLOYMENTS.c.deployment_id).where(
            _DEPLOYMENTS.c.environment_name == self.environment_name
        )

    # ── inbound work items ───────────────────────────────────────────────

    async def claim_inbound(
        self,
        *,
        deployment_id: str,
        dedup_key: str | None,
        channel_name: str,
        agent_id: str = "",
        assistant_id: str = "",
        payload: dict[str, Any],
        now: float | None = None,
        state: str = INBOUND_RECEIVED,
        ignored_reason: str | None = None,
        context_excluded: bool = False,
    ) -> tuple[dict[str, Any], str]:
        """Durably record one inbound message; return ``(record, outcome)``.

        This is the ACK point of the spine (channel-spine.md invariant A):
        once the outcome is anything but an exception, the source may
        acknowledge — the payload is persisted, so recovery does not depend
        on redelivery.

        ``state`` is the ingress classification, written with the record so no
        process loss can leave an unaddressed message driveable: RECEIVED (an
        admitted message), AUTHORIZED (an admitted authorization, waiting for
        its observation), OBSERVED (context only), or IGNORED (refused, with
        ``ignored_reason``). ``dedup_key=None`` (a platform without message
        ids) always records a new message, which still gets a recoverable work
        item.

        A message that already has a record keeps it. Outcomes:

        * ``claimed`` — the caller owns a RECEIVED item and drives it;
        * ``duplicate`` — the message settled (or died, for a signal that
          cannot revive it);
        * ``in_progress`` — a live owner holds it;
        * ``ignored`` — it was refused;
        * ``observed`` / ``authorized`` — it is OBSERVED or AUTHORIZED. The
          caller decides whether this inbound completes it (see
          :meth:`promote_inbound`).

        Only RECEIVED and AUTHORIZED requests admit work, so only they take a
        live item whose lease expired or revive a DEAD one. The insert and
        conditional takeover share a transaction; the takeover re-checks the
        lease, so concurrent redeliveries have one owner. A
        taken item keeps the input it was admitted with and its prior evidence.
        """
        if state not in _INBOUND_CLAIM_STATES:
            raise ValueError(f"not an inbound claim state: {state!r}")
        c = _INBOUND.c
        owner = new_owner_token()
        live = state == INBOUND_RECEIVED
        values: dict[str, Any] = {
            "item_id": uuid.uuid4().hex,
            "deployment_id": deployment_id,
            "dedup_key": dedup_key or None,
            "channel_name": channel_name,
            **({"assistant_id": assistant_id} if assistant_id else {"agent_id": agent_id}),
            **_payload_columns(payload),
            "state": state,
            "owner_token": owner if live else None,
            "lease_expires_at": _after(now, _inbound_lease_seconds()) if live else None,
        }
        if state == INBOUND_IGNORED:
            values["ignored_reason"] = str(ignored_reason or "")[:200]
            values["context_excluded"] = bool(context_excluded)
        if state == INBOUND_AUTHORIZED:
            values["authorization_expires_at"] = _after(now, _AUTHORIZATION_WAIT_SECONDS)
        admits = state in (INBOUND_RECEIVED, INBOUND_AUTHORIZED)
        identity = and_(c.deployment_id == deployment_id, c.dedup_key == (dedup_key or None))
        takeover_where = and_(
            identity,
            or_(
                and_(
                    c.state.in_(_states(*_INBOUND_LIVE_STATES)),
                    c.lease_expires_at <= _instant(now),
                ),
                c.state == _const(INBOUND_DEAD),
            ),
        )
        takeover_values = {
            "state": INBOUND_RECEIVED,
            "owner_token": owner,
            "generation": c.generation + 1,
            "lease_expires_at": _after(now, _inbound_lease_seconds()),
            "updated_at": func.now(),
        }

        async def claim_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            binding = (
                select(_DEPLOYMENTS.c.deployment_id)
                .where(
                    _DEPLOYMENTS.c.deployment_id == deployment_id,
                    _DEPLOYMENTS.c.environment_name == self.environment_name,
                )
                .cte("binding")
            )
            cols = [name for name in values if name != "deployment_id"]
            ins = (
                pg_insert(_INBOUND)
                .from_select(
                    ["deployment_id", *cols],
                    select(
                        binding.c.deployment_id,
                        *(_pg_col_expr(_INBOUND, name, values[name]) for name in cols),
                    ),
                )
                .on_conflict_do_nothing(index_elements=["deployment_id", "dedup_key"])
                .returning(*_INBOUND.c)
                .cte("ins")
            )
            row = (await conn.execute(select(ins).select_from(binding.outerjoin(ins, sql_true())))).first()
            if row is None:
                raise ValueError("channel binding is absent from this Environment")
            mapping = dict(row._mapping)
            if mapping.get("item_id") is not None:
                record = _inbound_view(mapping)
                assert record is not None
                return record, _WRITTEN_OUTCOMES[record["state"]]
            if admits:
                taken = (
                    await conn.execute(
                        update(_INBOUND).where(takeover_where).values(**takeover_values).returning(*_INBOUND.c)
                    )
                ).first()
                if taken is not None:
                    record = _inbound_view(dict(taken._mapping))
                    assert record is not None
                    return record, CLAIM_OUTCOME_CLAIMED
            existing = (await conn.execute(select(_INBOUND).where(identity))).first()
            record = _inbound_view(dict(existing._mapping) if existing is not None else None)
            if record is None:
                # Re-attempt insert in the rare window where an expired row was purged concurrently.
                return _FALLBACK
            return record, None

        async def claim(conn: AsyncConnection) -> tuple[dict[str, Any], str]:
            # Serialize dedup insertion before it can retain a shared duplicate
            # lock that a concurrent takeover would need to upgrade.
            binding = await conn.scalar(
                select(_DEPLOYMENTS.c.deployment_id)
                .where(
                    _DEPLOYMENTS.c.deployment_id == deployment_id,
                    _DEPLOYMENTS.c.environment_name == self.environment_name,
                )
                .with_for_update()
            )
            if binding is None:
                raise ValueError("channel binding is absent from this Environment")
            inserted = await insert_if_absent(
                conn, _INBOUND, values, index_columns=("deployment_id", "dedup_key"),
            )
            written = inserted
            if not inserted and admits:
                changed = await conn.execute(
                    update(_INBOUND).where(takeover_where).values(**takeover_values)
                )
                written = changed.rowcount == 1
            row = (await conn.execute(
                select(_INBOUND)
                .where(c.item_id == values["item_id"] if inserted else identity)
                .with_for_update()
            )).first()
            record = _inbound_view(dict(row._mapping) if row is not None else None)
            if record is None:
                raise RuntimeError("inbound record vanished after its conflicting insert")
            if written:
                return record, _WRITTEN_OUTCOMES[record["state"]]
            current = record["state"]
            if current == INBOUND_SETTLED:
                return record, CLAIM_OUTCOME_DUPLICATE
            if current in (INBOUND_IGNORED, INBOUND_OBSERVED, INBOUND_AUTHORIZED):
                return record, _WRITTEN_OUTCOMES[current]
            if current == INBOUND_DEAD and not admits:
                return record, CLAIM_OUTCOME_DUPLICATE
            return record, CLAIM_OUTCOME_IN_PROGRESS

        pg_result = await autocommit(claim_pg)
        if pg_result is not _FALLBACK:
            record, outcome = pg_result
            if outcome is not None:
                return record, outcome
            current = record["state"]
            if current == INBOUND_SETTLED:
                return record, CLAIM_OUTCOME_DUPLICATE
            if current in (INBOUND_IGNORED, INBOUND_OBSERVED, INBOUND_AUTHORIZED):
                return record, _WRITTEN_OUTCOMES[current]
            if current == INBOUND_DEAD and not admits:
                return record, CLAIM_OUTCOME_DUPLICATE
            return record, CLAIM_OUTCOME_IN_PROGRESS

        return await transaction(claim)

    async def promote_inbound(
        self,
        *,
        item_id: str,
        expected_state: str,
        expected_generation: int,
        payload: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Admit one OBSERVED or AUTHORIZED record: take it as an owned RECEIVED item.

        ``payload`` is the admitted input, assembled by the ingress from the
        message's first recorded content and the admitting signal. The
        condition pins the state and generation that were read, so of two
        racing admissions exactly one wins and the record is sent at most
        once; a record carrying a recall is never admitted. Returns the owned
        item, or ``None`` when the record changed first.
        """
        if expected_state not in _INBOUND_UNADMITTED_STATES:
            raise ValueError(f"not an unadmitted inbound state: {expected_state!r}")
        c = _INBOUND.c
        stmt = (
            update(_INBOUND)
            .where(
                c.item_id == item_id,
                c.state == expected_state,
                c.generation == int(expected_generation),
                c.recall_event_id.is_(None),
            )
            .values(
                state=INBOUND_RECEIVED,
                owner_token=new_owner_token(),
                generation=c.generation + 1,
                lease_expires_at=_after(now, _inbound_lease_seconds()),
                updated_at=func.now(),
                **_payload_columns(payload),
            )
        )

        async def change_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (await conn.execute(stmt.returning(*_INBOUND.c))).first()
            return None if row is None else _inbound_view(dict(row._mapping))

        pg_result = await autocommit(change_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def change(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(stmt)
            if changed.rowcount != 1:
                return None
            row = (await conn.execute(
                select(_INBOUND).where(_INBOUND.c.item_id == item_id)
            )).one()
            return _inbound_view(dict(row._mapping))

        return await transaction(change)

    async def observe_authorized_inbound(
        self,
        *,
        item_id: str,
        expected_generation: int,
        payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Record the content of an AUTHORIZED message that will not run.

        An authorization's message can be recalled before its observation
        arrives. The observation still supplies the recalled message's place
        in the conversation's context, so the record becomes OBSERVED with
        that content, never RECEIVED.
        """
        c = _INBOUND.c
        stmt = (
            update(_INBOUND)
            .where(
                c.item_id == item_id,
                c.state == INBOUND_AUTHORIZED,
                c.generation == int(expected_generation),
            )
            .values(
                state=INBOUND_OBSERVED,
                generation=c.generation + 1,
                updated_at=func.now(),
                **_payload_columns(payload),
            )
        )

        async def change_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (await conn.execute(stmt.returning(*_INBOUND.c))).first()
            return None if row is None else _inbound_view(dict(row._mapping))

        pg_result = await autocommit(change_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def change(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(stmt)
            if changed.rowcount != 1:
                return None
            row = (await conn.execute(
                select(_INBOUND).where(_INBOUND.c.item_id == item_id)
            )).one()
            return _inbound_view(dict(row._mapping))

        return await transaction(change)

    async def refuse_unadmitted_inbound(
        self,
        *,
        item_id: str,
        expected_state: str,
        expected_generation: int,
        reason: str,
    ) -> bool:
        """Move one OBSERVED or AUTHORIZED record to IGNORED, out of context.

        Used when a later signal for the message contradicts the identity the
        record holds. A refused message never joins retained context.
        """
        if expected_state not in _INBOUND_UNADMITTED_STATES:
            raise ValueError(f"not an unadmitted inbound state: {expected_state!r}")
        c = _INBOUND.c
        changed = await execute(
            update(_INBOUND)
            .where(
                c.item_id == item_id,
                c.state == expected_state,
                c.generation == int(expected_generation),
            )
            .values(
                state=INBOUND_IGNORED,
                ignored_reason=str(reason)[:200],
                context_excluded=True,
                updated_at=func.now(),
            )
        )
        return changed == 1

    async def expire_authorizations(
        self, *, limit: int = 50, now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Move AUTHORIZED records whose wait has expired to DEAD, with evidence.

        The transaction locks due records, skipping those another replica is
        expiring, then updates and reads them before releasing those locks.
        Returns the expired records for the caller to report.
        """
        c = _INBOUND.c
        due = (
            select(c.item_id)
            .where(
                c.state == _const(INBOUND_AUTHORIZED),
                c.deployment_id.in_(self._owned_deployments()),
                c.authorization_expires_at <= _instant(now),
            )
            .order_by(c.authorization_expires_at)
            .limit(int(limit))
            .with_for_update(skip_locked=True)
        )

        async def expire_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            due_cte = due.cte("due")
            rows = (
                await conn.execute(
                    update(_INBOUND)
                    .where(
                        c.item_id == due_cte.c.item_id,
                        c.state == _const(INBOUND_AUTHORIZED),
                    )
                    .values(
                        state=INBOUND_DEAD,
                        last_error="the observation of this authorized message never arrived",
                        updated_at=func.now(),
                    )
                    .returning(*_INBOUND.c)
                )
            ).all()
            return _views([dict(row._mapping) for row in rows])

        pg_result = await autocommit(expire_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def expire(conn: AsyncConnection) -> list[dict[str, Any]]:
            keys = list((await conn.execute(due)).scalars())
            if not keys:
                return []
            await conn.execute(
                update(_INBOUND)
                .where(c.item_id.in_(keys), c.state == _const(INBOUND_AUTHORIZED))
                .values(
                    state=INBOUND_DEAD,
                    last_error="the observation of this authorized message never arrived",
                    updated_at=func.now(),
                )
            )
            rows = (await conn.execute(select(_INBOUND).where(c.item_id.in_(keys)))).all()
            return _views([dict(row._mapping) for row in rows])

        return await transaction(expire)

    async def _update_owned(
        self,
        item_id: str,
        owner_token: str,
        generation: int,
        values: dict[str, Any],
        *states: str,
    ) -> bool:
        changed = await execute(
            update(_INBOUND)
            .where(_owned(item_id, owner_token, generation, *states))
            .values(**values, updated_at=func.now())
        )
        return changed == 1

    async def begin_inbound_dispatch(
        self, *, item_id: str, owner_token: str, generation: int,
        now: float | None = None,
    ) -> bool:
        """Move the owned item into DISPATCHING with a renewed lease."""
        return await self._update_owned(
            item_id, owner_token, generation,
            {
                "state": INBOUND_DISPATCHING,
                "lease_expires_at": _after(now, _inbound_lease_seconds()),
            },
        )

    async def renew_inbound_lease(
        self, *, item_id: str, owner_token: str, generation: int,
        now: float | None = None,
    ) -> bool:
        """Renew the owned item's lease; ``False`` when another worker owns the item."""
        return await self._update_owned(
            item_id, owner_token, generation,
            {"lease_expires_at": _after(now, _inbound_lease_seconds())},
        )

    async def bind_inbound_dispatch(
        self,
        *,
        item_id: str,
        owner_token: str,
        generation: int,
        session_id: str | None = None,
        conversation_key: str | None = None,
    ) -> bool:
        """Record the owned item's Session and the conversation it was resolved for.

        A re-drive reuses the bound Session without resolving it again, so it
        reads ``conversation_key`` from here to take the same conversation
        lock. Whether the message already reached the Session is the
        Session's own record: its input carries the item's id as
        ``client_message_id`` (channel-spine.md, "one input per message").
        """
        values: dict[str, Any] = {}
        if session_id is not None:
            values["session_id"] = session_id
        if conversation_key is not None:
            values["resolved_conversation_key"] = conversation_key
        return await self._update_owned(item_id, owner_token, generation, values)

    async def capture_inbound_account(
        self, *, item_id: str, owner_token: str, generation: int, user_id: str,
    ) -> dict[str, Any] | None:
        """Keep the account a linked binding's message runs as; return the payload.

        Written once, under the owner fence and only while no account is
        kept, so recovery, a steal or a redelivery runs the message as the
        account its first drive resolved. ``None`` when this worker does not
        own the item.
        """
        stmt = (
            update(_INBOUND)
            .where(
                _owned(item_id, owner_token, generation),
                _INBOUND.c.execution_user_id == "",
            )
            .values(creator_user_id=user_id, execution_user_id=user_id, updated_at=func.now())
        )

        async def change_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (await conn.execute(stmt.returning(*_INBOUND.c))).first()
            if row is None:
                return None
            captured = _inbound_view(dict(row._mapping))
            assert captured is not None
            return dict(captured["payload"])

        pg_result = await autocommit(change_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def change(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(stmt)
            if changed.rowcount != 1:
                return None
            row = (await conn.execute(
                select(_INBOUND).where(_INBOUND.c.item_id == item_id)
            )).one()
            captured = _inbound_view(dict(row._mapping))
            assert captured is not None
            return dict(captured["payload"])

        return await transaction(change)

    async def mark_inbound_answer(
        self,
        *,
        item_id: str,
        owner_token: str,
        generation: int,
        interaction_ref: str,
        question_index: int,
    ) -> bool:
        """Record which shown question this item answers, before it is used.

        A re-drive reads the mark instead of re-reading the message against
        the question shown *now*, which may already be the next one.
        """
        return await self._update_owned(
            item_id, owner_token, generation,
            {"answer_ref": interaction_ref, "answer_question_index": int(question_index)},
        )

    async def topic_has_participation(
        self, *, deployment_id: str, conversation: str, binding_revision: str,
    ) -> bool:
        """Whether the agent already answered a message of this topic and revision.

        A settled message is one the agent took part in. Participation, like
        retained context, belongs to one binding revision: editing the binding
        starts the topic afresh.
        """
        c = _INBOUND.c
        return bool(await fetch_value(select(exists().where(
            c.deployment_id == deployment_id,
            c.conversation == conversation,
            c.binding_revision == binding_revision,
            c.state == _const(INBOUND_SETTLED),
        ))))

    async def record_inbound_judgment(
        self, *, item_id: str, owner_token: str, generation: int,
        judgment: dict[str, Any],
    ) -> bool:
        """Keep the owned item's response judgment, once, before anything acts on it.

        A re-drive after a host failure reads the recorded judgment instead of
        asking the judge again, so one message gets one decision.
        """
        judged_at = from_iso(judgment.get("judged_at"))
        changed = await execute(
            update(_INBOUND)
            .where(
                _owned(item_id, owner_token, generation, INBOUND_DISPATCHING),
                _INBOUND.c.judged_at.is_(None),
            )
            .values(
                judgment_respond=judgment.get("respond") is True,
                judgment_reason=str(judgment.get("reason") or ""),
                judgment_judge=judgment.get("judge"),
                judged_at=judged_at if judged_at is not None else func.now(),
                updated_at=func.now(),
            )
        )
        return changed == 1

    async def suppress_judged_inbound(
        self, *, item_id: str, owner_token: str, generation: int,
    ) -> dict[str, Any] | None:
        """Return a message the judge declined from DISPATCHING to OBSERVED.

        The message stays retained context. A copy of it that addressed the
        agent while it was being judged marked it explicitly attended; such a
        record is never suppressed, so the explicit signal is not lost.
        """
        c = _INBOUND.c
        stmt = (
            update(_INBOUND)
            .where(
                _owned(item_id, owner_token, generation, INBOUND_DISPATCHING),
                c.explicit_attention.is_(False),
            )
            .values(
                state=INBOUND_OBSERVED,
                owner_token=None,
                lease_expires_at=None,
                generation=c.generation + 1,
                updated_at=func.now(),
            )
        )

        async def change_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (await conn.execute(stmt.returning(*_INBOUND.c))).first()
            return None if row is None else _inbound_view(dict(row._mapping))

        pg_result = await autocommit(change_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def change(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(stmt)
            if changed.rowcount != 1:
                return None
            row = (await conn.execute(
                select(_INBOUND).where(_INBOUND.c.item_id == item_id)
            )).one()
            return _inbound_view(dict(row._mapping))

        return await transaction(change)

    async def has_explicit_attention(self, item_id: str) -> bool:
        c = _INBOUND.c
        return bool(await fetch_value(select(c.explicit_attention).where(c.item_id == item_id)))

    async def note_explicit_attention(self, *, item_id: str) -> bool:
        """Record a later copy addressing the agent.

        Unfenced: the mark is the same whoever writes it, and the judge's
        owner reads it before suppressing the message. Main-agent turns
        use the mark to tell the agent it was mentioned.
        """
        c = _INBOUND.c
        changed = await execute(
            update(_INBOUND)
            .where(
                c.item_id == item_id,
                c.state.in_(_states(*_INBOUND_LIVE_STATES)),
                c.selection.in_(_states("judge", "agent_decided")),
            )
            .values(explicit_attention=True, updated_at=func.now())
        )
        return changed == 1

    async def settle_inbound(
        self,
        *,
        item_id: str,
        owner_token: str,
        generation: int,
        session_id: str,
        submit_context: bool = False,
    ) -> bool:
        """Move the owned DISPATCHING item to SETTLED: the Session holds its input,
        or it answered a question.

        With ``submit_context`` the item and the retained messages its frozen
        input quotes are consumed as context in the same transaction, so the
        context a sent message quoted is never quoted again and an unsent one's
        is.
        Returns ``False`` when another worker owns the item; that successor
        settles it.
        """
        c = _INBOUND.c
        stmt = (
            update(_INBOUND)
            .where(_owned(item_id, owner_token, generation, INBOUND_DISPATCHING))
            .values(
                state=INBOUND_SETTLED,
                session_id=session_id,
                context_submitted=c.context_submitted | bool(submit_context),
                updated_at=func.now(),
            )
        )
        if not submit_context:
            return await execute(stmt) == 1

        async def settle(conn: AsyncConnection) -> bool:
            if conn.dialect.update_returning:
                settled = (
                    await conn.execute(
                        stmt.returning(c.deployment_id, c.frozen_content, c.frozen_context_ids)
                    )
                ).first()
            else:
                changed = await conn.execute(stmt)
                settled = (
                    await conn.execute(
                        select(c.deployment_id, c.frozen_content, c.frozen_context_ids).where(
                            c.item_id == item_id
                        )
                    )
                ).first() if changed.rowcount == 1 else None
            if settled is None:
                return False
            if settled.frozen_content is None:
                raise RuntimeError("retained channel input has no frozen context")
            quoted = list(settled.frozen_context_ids or [])
            if quoted:
                marked = (await conn.execute(
                    update(_INBOUND)
                    .where(c.deployment_id == settled.deployment_id, c.item_id.in_(quoted))
                    .values(context_submitted=True)
                )).rowcount
                if marked != len(quoted):
                    raise RuntimeError("channel context quoted by this message is missing")
            return True

        return await transaction(settle)

    async def mark_inbound_ignored(
        self, *, item_id: str, owner_token: str, generation: int, reason: str,
        exclude_from_context: bool = False,
    ) -> bool:
        """Move a live item to IGNORED: a terminal, ACK-safe refusal.

        A refusal can be decided at admission (RECEIVED) or when a recovered
        message is driven again (DISPATCHING), always before it is sent.
        """
        return await self._update_owned(
            item_id, owner_token, generation,
            {
                "state": INBOUND_IGNORED,
                "ignored_reason": str(reason)[:200],
                **({"context_excluded": True} if exclude_from_context else {}),
            },
        )

    async def fail_inbound(
        self,
        *,
        item_id: str,
        owner_token: str,
        generation: int,
        error: str,
        backoff: Sequence[float],
        now: float | None = None,
    ) -> str | None:
        """Record a failed drive on the owned item; return the state it is left in.

        ``backoff`` is the wait before each retry. While retries remain the item
        returns to RECEIVED with its lease expiring after the next wait — the
        reconciler's watermark, so nobody hot-loops a failing item; after the
        last it is DEAD with evidence, and only an explicit platform
        redelivery revives it. The count of recorded failures and the choice
        are made in the statement, from the stored count. ``None`` when another
        worker owns the item.
        """
        c = _INBOUND.c
        retries = len(backoff)
        values: dict[str, Any] = {
            "attempts": c.attempts + 1,
            "last_error": str(error)[:500],
            "updated_at": func.now(),
        }
        if retries:
            values["state"] = case((c.attempts < retries, INBOUND_RECEIVED), else_=INBOUND_DEAD)
            values["lease_expires_at"] = case(
                *((c.attempts == index, _after(now, wait)) for index, wait in enumerate(backoff)),
                else_=c.lease_expires_at,
            )
        else:
            values["state"] = INBOUND_DEAD

        stmt = (
            update(_INBOUND)
            .where(_owned(item_id, owner_token, generation))
            .ordered_values(
                *((name, value) for name, value in values.items() if name != "attempts"),
                ("attempts", values["attempts"]),
            )
        )

        async def fail_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (await conn.execute(stmt.returning(_INBOUND.c.state))).first()
            return None if row is None else str(row[0])

        pg_result = await autocommit(fail_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def fail(conn: AsyncConnection) -> str | None:
            changed = await conn.execute(stmt)
            if changed.rowcount != 1:
                return None
            return str((await conn.execute(
                select(_INBOUND.c.state).where(_INBOUND.c.item_id == item_id)
            )).scalar_one())

        return await transaction(fail)

    async def release_inbound_lease(
        self, *, item_id: str, owner_token: str, generation: int
    ) -> bool:
        """Hand back owned work without failing it or forgetting its dispatch.

        The lease expires now, so the reconciler takes the item through the
        normal generation fence. The attempt count is kept: it is part of the
        command identity.
        """
        return await self._update_owned(
            item_id, owner_token, generation, {"lease_expires_at": func.now()},
        )

    async def list_recoverable_inbound(
        self, *, limit: int = 50, now: float | None = None
    ) -> list[dict[str, Any]]:
        """Reconciler read: live items whose lease has expired, longest expired first.

        The ownership gate is :meth:`claim_inbound_for_recovery`; this read
        never transfers ownership.
        """
        c = _INBOUND.c
        return _views(await fetch_all(
            select(_INBOUND)
            .where(
                c.state.in_(_states(*_INBOUND_LIVE_STATES)),
                c.deployment_id.in_(self._owned_deployments()),
                c.lease_expires_at <= _instant(now),
            )
            .order_by(c.lease_expires_at, c.item_id)
            .limit(int(limit))
        ))

    async def claim_inbound_for_recovery(
        self, *, item_id: str, expected_generation: int, now: float | None = None
    ) -> dict[str, Any] | None:
        """Take ownership of an expired live item (reconciler re-drive).

        Fences forward (``generation + 1``) atop the exact generation the
        sweep read and re-verifies expiry in the same condition, so a live
        renewal between read and claim wins and this returns ``None``. The
        state is preserved: DISPATCHING tells the new owner a command may
        already exist (attach path); RECEIVED means dispatch never began.
        """
        c = _INBOUND.c
        stmt = (
            update(_INBOUND)
            .where(
                c.item_id == item_id,
                c.deployment_id.in_(self._owned_deployments()),
                c.state.in_(_states(*_INBOUND_LIVE_STATES)),
                c.generation == int(expected_generation),
                c.lease_expires_at <= _instant(now),
            )
            .values(
                owner_token=new_owner_token(),
                generation=c.generation + 1,
                lease_expires_at=_after(now, _inbound_lease_seconds()),
                updated_at=func.now(),
            )
        )

        async def change_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (await conn.execute(stmt.returning(*_INBOUND.c))).first()
            return None if row is None else _inbound_view(dict(row._mapping))

        pg_result = await autocommit(change_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def change(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(stmt)
            if changed.rowcount != 1:
                return None
            row = (await conn.execute(
                select(_INBOUND).where(_INBOUND.c.item_id == item_id)
            )).one()
            return _inbound_view(dict(row._mapping))

        return await transaction(change)

    async def claim_recoverable_inbound(
        self, *, limit: int = 50, now: float | None = None
    ) -> list[dict[str, Any]]:
        """List and claim up to ``limit`` expired live items in one round-trip on PostgreSQL."""
        c = _INBOUND.c

        async def claim_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            due = (
                select(c.item_id, c.generation)
                .where(
                    c.state.in_(_states(*_INBOUND_LIVE_STATES)),
                    c.deployment_id.in_(self._owned_deployments()),
                    c.lease_expires_at <= _instant(now),
                )
                .order_by(c.lease_expires_at, c.item_id)
                .limit(int(limit))
                .with_for_update(skip_locked=True)
                .cte("due")
            )
            rows = (
                await conn.execute(
                    update(_INBOUND)
                    .where(
                        c.item_id == due.c.item_id,
                        c.generation == due.c.generation,
                        c.state.in_(_states(*_INBOUND_LIVE_STATES)),
                        c.lease_expires_at <= _instant(now),
                    )
                    .values(
                        owner_token=new_owner_token(),
                        generation=c.generation + 1,
                        lease_expires_at=_after(now, _inbound_lease_seconds()),
                        updated_at=func.now(),
                    )
                    .returning(*_INBOUND.c)
                )
            ).all()
            return _views([dict(row._mapping) for row in rows])

        pg_result = await autocommit(claim_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        candidates = await self.list_recoverable_inbound(limit=limit, now=now)
        claimed: list[dict[str, Any]] = []
        for candidate in candidates:
            record = await self.claim_inbound_for_recovery(
                item_id=candidate["item_id"],
                expected_generation=int(candidate["generation"]),
                now=now,
            )
            if record is not None:
                claimed.append(record)
        return claimed

    async def get_inbound(self, item_id: str) -> dict[str, Any] | None:
        return _inbound_view(
            await fetch_one(select(_INBOUND).where(_INBOUND.c.item_id == item_id))
        )

    async def get_message_record(
        self, *, deployment_id: str, dedup_key: str,
    ) -> dict[str, Any] | None:
        """The record of one platform message, by the provider's dedup key."""
        c = _INBOUND.c
        return _inbound_view(await fetch_one(
            select(_INBOUND).where(c.deployment_id == deployment_id, c.dedup_key == dedup_key)
        ))

    async def record_recall(
        self, *, deployment_id: str, conversation_key: str,
        event_id: str, message_id: str, timestamp: str,
    ) -> bool:
        """Record external deletion without rewriting accepted Agent input.

        A recalled message that has not been admitted never runs: an admitting
        signal that arrives after the recall is refused (see
        :meth:`promote_inbound`). An AUTHORIZED record may not know its
        conversation yet — its observation carries that — so only a record
        that holds a conversation key is checked against the recall's. Keep
        the first deletion even if the channel assigns a fresh event ID or
        timestamp on redelivery. If a deletion arrives first, reserve the
        message identity so a late delivery cannot resurrect it.
        """
        if not all((deployment_id, conversation_key, event_id, message_id, timestamp)):
            raise ValueError("recall event identity is incomplete")
        if event_id == message_id:
            raise ValueError("recall event and target must have different identities")
        c = _INBOUND.c
        awaiting_content = and_(
            c.state == INBOUND_AUTHORIZED, func.coalesce(c.conversation_key, "") == "",
        )
        mark = (
            update(_INBOUND)
            .where(
                c.deployment_id == deployment_id,
                c.dedup_key == message_id,
                c.recall_event_id.is_(None),
                or_(c.conversation_key == conversation_key, awaiting_content),
            )
            .values(recall_event_id=event_id, recall_timestamp=timestamp, updated_at=func.now())
        )
        if await execute(mark) == 1:
            return True
        target = await self.get_message_record(deployment_id=deployment_id, dedup_key=message_id)
        if target is None or target["recall"] is None:
            async def reserve(conn: AsyncConnection) -> bool:
                d = _DEPLOYMENTS.c
                binding = (await conn.execute(
                    select(d.agent_id, d.assistant_id, d.scene).where(
                        d.deployment_id == deployment_id,
                        d.environment_name == self.environment_name,
                    ).with_for_update()
                )).one_or_none()
                if binding is None:
                    return False
                return await insert_if_absent(
                    conn, _INBOUND,
                    {
                        "item_id": uuid.uuid4().hex, "deployment_id": deployment_id,
                        "agent_id": binding.agent_id, "assistant_id": binding.assistant_id,
                        "channel_name": binding.scene.removeprefix("channel:"),
                        "dedup_key": message_id, "conversation_key": conversation_key,
                        "state": INBOUND_IGNORED, "ignored_reason": "recalled",
                        "recall_event_id": event_id, "recall_timestamp": timestamp,
                    },
                    index_columns=("deployment_id", "dedup_key"),
                )

            # The original may arrive before the lookup or the reservation.
            if (target is None and await transaction(reserve)) or await execute(mark) == 1:
                return True
            target = await self.get_message_record(deployment_id=deployment_id, dedup_key=message_id)
            if target is None:
                return False
        target_key = target["payload"]["conversation_key"]
        if not (target["state"] == INBOUND_AUTHORIZED and not target_key) and (
            target_key != conversation_key
        ):
            raise RuntimeError("recall target conversation identity changed")
        return target["recall"] is not None

    async def is_inbound_recalled(self, item_id: str) -> bool:
        c = _INBOUND.c
        return await fetch_value(select(c.recall_event_id).where(c.item_id == item_id)) is not None

    async def recall_notice_target(
        self, *, deployment_id: str, message_id: str,
    ) -> dict[str, Any] | None:
        """Only notify a Session that still holds or is answering the original input."""
        c, i, r = _INBOUND.c, _SESSION_INPUTS.c, _SESSION_RESPONSES.c
        return await fetch_one(
            select(c.item_id, c.session_id, c.participant, c.message_timestamp)
            .select_from(_INBOUND)
            .join(_SESSION_INPUTS, and_(i.session_id == c.session_id, i.client_message_id == c.item_id))
            .outerjoin(_SESSION_RESPONSES, and_(
                r.session_id == i.session_id, r.response_id == i.response_id,
            ))
            .where(
                c.deployment_id == deployment_id, c.dedup_key == message_id,
                c.recall_event_id.is_not(None), i.source == "channel",
                i.state.in_(("pending", "delivered", "admitted")),
                or_(i.response_id.is_(None), r.status != "ended"),
            )
        )

    async def collect_unsubmitted_context(
        self, item: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """The retained messages a turn of ``item`` quotes, oldest first.

        Context is the conversation's not-yet-consumed messages in the item's
        binding revision, no later than the item's own message, at most
        :data:`CONTEXT_WINDOW_MESSAGES` of the most recent. It does not depend
        on the account a message runs as: what was said in a room is context
        for whoever the agent answers there.
        """
        payload = item["payload"]
        if not payload.get("retain_context"):
            return []
        if not all(payload.get(key) for key in (
            "conversation", "binding_revision", "message_timestamp",
        )):
            raise RuntimeError("channel context ordering identity is incomplete")
        c = _INBOUND.c
        window = (
            select(*_CONTEXT_COLUMNS)
            .where(
                *_context_candidates(
                    item["deployment_id"], payload["conversation"], payload["binding_revision"],
                ),
                c.message_timestamp <= payload["message_timestamp"],
                c.item_id != item["item_id"],
            )
            .order_by(c.message_timestamp.desc(), c.dedup_key.desc())
            .limit(CONTEXT_WINDOW_MESSAGES)
            .subquery()
        )
        rows = await fetch_all(
            select(window).order_by(window.c.message_timestamp, window.c.dedup_key)
        )
        return [_context_entry(row) for row in rows]

    async def frozen_context(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        """Read exactly the frozen history in order, rechecking scope and recalls.

        A new window scan could pick up late messages or lose an item that
        another turn has since consumed. A withdrawal after freezing applies
        to both text and files until the Session accepts the input.
        """
        ids = (item.get("frozen_input") or {}).get("context_item_ids")
        if not ids:
            return []
        payload = item["payload"]
        c = _INBOUND.c
        rows = await fetch_all(
            select(*_CONTEXT_COLUMNS).where(
                c.item_id.in_(ids),
                c.item_id != item["item_id"],
                c.deployment_id == item["deployment_id"],
                c.conversation == payload["conversation"],
                c.binding_revision == payload["binding_revision"],
                c.retain_context,
                ~c.context_excluded,
                c.provider_ignore_reason.is_(None),
            )
        )
        by_id = {row["item_id"]: _context_entry(row) for row in rows}
        return [by_id[item_id] for item_id in ids if item_id in by_id]

    async def freeze_inbound_input(
        self, *, item_id: str, owner_token: str, generation: int,
        content: str, context: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Freeze one accepted input under the dispatch owner fence; return it.

        Written once: a re-drive submits the input the first drive froze. When
        ``context`` filled the window, the older retained messages it left out
        are consumed in the same transaction, so a later turn never quotes a
        message older than one this turn quoted. ``None`` when another worker
        owns the item.
        """
        c = _INBOUND.c
        quoted = [str(entry["item_id"]) for entry in context]

        async def freeze_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            upd_stmt = (
                update(_INBOUND)
                .where(
                    _owned(item_id, owner_token, generation, INBOUND_DISPATCHING),
                    c.frozen_content.is_(None),
                )
                .values(frozen_content=content, frozen_context_ids=quoted, updated_at=func.now())
            )
            if len(context) < CONTEXT_WINDOW_MESSAGES:
                frozen = (
                    await conn.execute(
                        upd_stmt.returning(c.frozen_content, c.frozen_context_ids)
                    )
                ).first()
                if frozen is not None:
                    return {
                        "content": frozen.frozen_content,
                        "context_item_ids": list(frozen.frozen_context_ids or []),
                    }
            else:
                oldest = context[0]
                upd_cte = upd_stmt.returning(
                    c.deployment_id, c.conversation, c.binding_revision,
                    c.frozen_content, c.frozen_context_ids,
                ).cte("upd")
                mark_older = (
                    update(_INBOUND)
                    .where(
                        c.deployment_id == upd_cte.c.deployment_id,
                        c.conversation == upd_cte.c.conversation,
                        c.binding_revision == upd_cte.c.binding_revision,
                        c.retain_context,
                        ~c.context_submitted,
                        ~c.context_excluded,
                        c.provider_ignore_reason.is_(None),
                        c.item_id != item_id,
                        tuple_(c.message_timestamp, c.dedup_key)
                        < tuple_(str(oldest["timestamp"]), str(oldest["message_id"])),
                    )
                    .values(context_submitted=True)
                    .cte("mark_older")
                )
                frozen = (
                    await conn.execute(
                        select(upd_cte.c.frozen_content, upd_cte.c.frozen_context_ids)
                        .add_cte(mark_older)
                    )
                ).first()
                if frozen is not None:
                    return {
                        "content": frozen.frozen_content,
                        "context_item_ids": list(frozen.frozen_context_ids or []),
                    }
            existing = (
                await conn.execute(
                    select(c.frozen_content, c.frozen_context_ids).where(
                        _owned(item_id, owner_token, generation, INBOUND_DISPATCHING)
                    )
                )
            ).first()
            if existing is None or existing.frozen_content is None:
                return None
            return {
                "content": existing.frozen_content,
                "context_item_ids": list(existing.frozen_context_ids or []),
            }

        pg_result = await autocommit(freeze_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def freeze(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(
                update(_INBOUND)
                .where(
                    _owned(item_id, owner_token, generation, INBOUND_DISPATCHING),
                    c.frozen_content.is_(None),
                )
                .values(frozen_content=content, frozen_context_ids=quoted, updated_at=func.now())
            )
            frozen = (await conn.execute(
                select(
                    c.deployment_id, c.conversation, c.binding_revision,
                    c.frozen_content, c.frozen_context_ids,
                ).where(c.item_id == item_id)
            )).first() if changed.rowcount == 1 else None
            if frozen is None:
                frozen = (await conn.execute(
                    select(c.frozen_content, c.frozen_context_ids)
                    .where(_owned(item_id, owner_token, generation, INBOUND_DISPATCHING))
                )).first()
                if frozen is None or frozen.frozen_content is None:
                    return None
            elif len(context) >= CONTEXT_WINDOW_MESSAGES:
                oldest = context[0]
                await conn.execute(
                    update(_INBOUND)
                    .where(
                        *_context_candidates(
                            frozen.deployment_id, frozen.conversation, frozen.binding_revision,
                        ),
                        c.item_id != item_id,
                        tuple_(c.message_timestamp, c.dedup_key)
                        < tuple_(str(oldest["timestamp"]), str(oldest["message_id"])),
                    )
                    .values(context_submitted=True)
                )
            return {
                "content": frozen.frozen_content,
                "context_item_ids": list(frozen.frozen_context_ids or []),
            }

        return await transaction(freeze)

    async def exclude_inbound_from_context(self, item: dict[str, Any]) -> None:
        """Keep an answer to a question out of later turns' conversation context.

        Only this item moves: earlier retained messages it did not consume stay
        pending for the next turn.
        """
        if not await self._update_owned(
            item["item_id"], item["owner_token"], int(item["generation"]),
            {"context_excluded": True},
        ):
            raise RuntimeError("channel answer lost dispatch ownership before leaving the context")

    # ── conversation continuity ──────────────────────────────────────────

    @staticmethod
    def _conversation(
        table: Any, deployment_id: str, conversation_key: str, execution_user_id: str,
    ) -> ColumnElement[bool]:
        return and_(
            table.c.deployment_id == deployment_id,
            table.c.execution_user_id == execution_user_id,
            table.c.conversation_key == conversation_key,
        )

    async def get_conversation(
        self, *, deployment_id: str, conversation_key: str, execution_user_id: str = "",
    ) -> dict[str, Any] | None:
        row = await fetch_one(select(_CONVERSATIONS).where(self._conversation(
            _CONVERSATIONS, deployment_id, conversation_key, execution_user_id,
        )))
        return None if row is None else _times(row, "created_at", "updated_at")

    async def upsert_conversation(
        self,
        *,
        deployment_id: str,
        conversation_key: str,
        session_id: str,
        replaces_session_id: str | None = None,
        execution_user_id: str = "",
    ) -> dict[str, Any] | None:
        """Map the key to ``session_id``; return the mapping that holds.

        A first mapping inserts, and of racing first mappings one wins and the
        others read it back. A replacement (a terminated Session swapped for a
        fresh one) matches the Session it replaces, so two racing callbacks
        cannot both replace and orphan a Session; it returns ``None`` when it
        lost. The replaced Session's output stops reaching this binding: the
        conversation continues in the new one.
        """
        if replaces_session_id is None:
            values = {
                "deployment_id": deployment_id,
                "execution_user_id": execution_user_id,
                "conversation_key": conversation_key,
                "session_id": session_id,
            }

            async def create_pg(conn: AsyncConnection) -> Any:
                if conn.dialect.name != "postgresql":
                    return _FALLBACK
                inserted = (
                    await conn.execute(
                        pg_insert(_CONVERSATIONS)
                        .values(**values)
                        .on_conflict_do_nothing(
                            index_elements=["deployment_id", "execution_user_id", "conversation_key"]
                        )
                        .returning(*_CONVERSATIONS.c)
                    )
                ).first()
                if inserted is not None:
                    return _times(dict(inserted._mapping), "created_at", "updated_at")
                row = (
                    await conn.execute(
                        select(_CONVERSATIONS).where(
                            self._conversation(
                                _CONVERSATIONS, deployment_id, conversation_key, execution_user_id
                            )
                        )
                    )
                ).first()
                if row is None:
                    return _FALLBACK
                return _times(dict(row._mapping), "created_at", "updated_at")

            pg_result = await autocommit(create_pg)
            if pg_result is not _FALLBACK:
                return pg_result

            async def create(conn: AsyncConnection) -> dict[str, Any]:
                await conn.execute(insert_if_absent_primary_key(
                    conn, _CONVERSATIONS, values,
                ))
                row = (await conn.execute(
                    select(_CONVERSATIONS).where(self._conversation(
                        _CONVERSATIONS, deployment_id, conversation_key, execution_user_id,
                    )).with_for_update(read=True)
                )).one()
                return _times(dict(row._mapping), "created_at", "updated_at")

            return await transaction(create)

        async def replace_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            upd = (
                update(_CONVERSATIONS)
                .where(
                    self._conversation(
                        _CONVERSATIONS, deployment_id, conversation_key, execution_user_id,
                    ),
                    _CONVERSATIONS.c.session_id == replaces_session_id,
                )
                .values(session_id=session_id, updated_at=func.now())
                .returning(*_CONVERSATIONS.c)
                .cte("upd")
            )
            del_sub = (
                delete(_SUBSCRIPTIONS)
                .where(
                    _SUBSCRIPTIONS.c.deployment_id == deployment_id,
                    _SUBSCRIPTIONS.c.session_id == replaces_session_id,
                    exists(select(literal(1)).select_from(upd)),
                )
                .cte("del_sub")
            )
            o = _OUTBOX.c
            del_outbox = (
                delete(_OUTBOX)
                .where(
                    o.deployment_id == deployment_id,
                    o.session_id == replaces_session_id,
                    o.state == _const(OUTBOX_PENDING),
                    o.next_attempt_at.is_(None),
                    exists(select(literal(1)).select_from(upd)),
                )
                .cte("del_outbox")
            )
            row = (
                await conn.execute(
                    select(upd).add_cte(del_sub, del_outbox)
                )
            ).first()
            return None if row is None else _times(dict(row._mapping), "created_at", "updated_at")

        pg_result = await autocommit(replace_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def replace(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(
                update(_CONVERSATIONS)
                .where(
                    self._conversation(
                        _CONVERSATIONS, deployment_id, conversation_key, execution_user_id,
                    ),
                    _CONVERSATIONS.c.session_id == replaces_session_id,
                )
                .values(session_id=session_id, updated_at=func.now())
            )
            replaced = (await conn.execute(
                select(_CONVERSATIONS).where(self._conversation(
                    _CONVERSATIONS, deployment_id, conversation_key, execution_user_id,
                ))
            )).first() if changed.rowcount == 1 else None
            if replaced is None:
                return None
            await _end_subscription(conn, deployment_id, replaces_session_id)
            return _times(dict(replaced._mapping), "created_at", "updated_at")

        return await transaction(replace)

    # ── per-conversation dispatch lock ───────────────────────────────────

    async def acquire_conversation_lock(
        self,
        *,
        deployment_id: str,
        conversation_key: str,
        owner: str,
        execution_user_id: str = "",
        now: float | None = None,
    ) -> int | None:
        """Take the conversation's dispatch lock; its generation, or ``None`` on contention.

        Serializes drives within one conversation, so two inbound messages
        never answer, stop or quote around each other in the same Session.
        Acquires when the lock
        is free or its lease lapsed (a stopped holder); every acquisition
        raises the generation, and renewal and release match ``(owner,
        generation)``, so a holder whose lease lapsed cannot renew or release
        its successor's lock.
        """
        identity = self._conversation(_LOCKS, deployment_id, conversation_key, execution_user_id)

        async def acquire_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            exp = _after(now, _CONVERSATION_LOCK_SECONDS)
            stmt = (
                pg_insert(_LOCKS)
                .values(
                    deployment_id=deployment_id,
                    execution_user_id=execution_user_id,
                    conversation_key=conversation_key,
                    owner=owner,
                    generation=1,
                    expires_at=exp,
                )
                .on_conflict_do_update(
                    index_elements=["deployment_id", "execution_user_id", "conversation_key"],
                    set_={
                        "owner": owner,
                        "expires_at": exp,
                        "generation": _LOCKS.c.generation + 1,
                    },
                    where=or_(_LOCKS.c.owner.is_(None), _LOCKS.c.expires_at <= _instant(now)),
                )
                .returning(_LOCKS.c.generation)
            )
            gen = (await conn.execute(stmt)).scalar_one_or_none()
            return None if gen is None else int(gen)

        pg_result = await autocommit(acquire_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def acquire(conn: AsyncConnection) -> int | None:
            await conn.execute(insert_if_absent_primary_key(
                conn, _LOCKS,
                {
                    "deployment_id": deployment_id,
                    "execution_user_id": execution_user_id,
                    "conversation_key": conversation_key,
                    "owner": None,
                    "generation": 0,
                    "expires_at": None,
                },
            ))
            changed = await conn.execute(
                update(_LOCKS)
                .where(identity, or_(_LOCKS.c.owner.is_(None), _LOCKS.c.expires_at <= _instant(now)))
                .values(
                    owner=owner,
                    expires_at=_after(now, _CONVERSATION_LOCK_SECONDS),
                    generation=_LOCKS.c.generation + 1,
                )
            )
            if changed.rowcount != 1:
                return None
            return int((await conn.execute(
                select(_LOCKS.c.generation).where(identity)
            )).scalar_one())

        return await transaction(acquire)

    async def renew_conversation_lock(
        self,
        *,
        deployment_id: str,
        conversation_key: str,
        owner: str,
        generation: int,
        execution_user_id: str = "",
        now: float | None = None,
    ) -> bool:
        """Extend the lock held by ``owner`` at ``generation``; ``False`` if it was taken."""
        changed = await execute(
            update(_LOCKS)
            .where(
                self._conversation(_LOCKS, deployment_id, conversation_key, execution_user_id),
                _LOCKS.c.owner == owner,
                _LOCKS.c.generation == int(generation),
            )
            .values(expires_at=_after(now, _CONVERSATION_LOCK_SECONDS))
        )
        return changed == 1

    async def release_conversation_lock(
        self,
        *,
        deployment_id: str,
        conversation_key: str,
        owner: str,
        execution_user_id: str = "",
        generation: int,
    ) -> None:
        """Release iff still held by ``owner`` at ``generation`` (never steal)."""
        await execute(
            update(_LOCKS)
            .where(
                self._conversation(_LOCKS, deployment_id, conversation_key, execution_user_id),
                _LOCKS.c.owner == owner,
                _LOCKS.c.generation == int(generation),
            )
            .values(owner=None, expires_at=None)
        )

    # ── output subscriptions ─────────────────────────────────────────────

    async def subscribe_to_output(
        self, *, session_id: str, deployment_id: str, channel_name: str,
        reply_context: dict[str, Any], conversation_key: str | None,
        after_seq: int | None, streaming: bool,
    ) -> None:
        """Bind a destination for the Session lifetime without replaying history.

        ``after_seq`` is the Session's output position now (computed inline when
        ``None``). The first input's destination and position stay: a later
        input in the Session neither replaces the destination nor moves the
        position.
        """
        async def subscribe_fast(conn: AsyncConnection) -> None:
            resolved_after = (
                select(func.coalesce(func.max(_SESSION_OUTPUT.c.seq), 0))
                .where(_SESSION_OUTPUT.c.session_id == session_id)
                .scalar_subquery()
                if after_seq is None
                else int(after_seq)
            )
            await conn.execute(insert_if_absent_primary_key(
                conn, _SUBSCRIPTIONS,
                {
                    "deployment_id": deployment_id,
                    "session_id": session_id,
                    "channel_name": channel_name,
                    "reply_context": dict(reply_context),
                    "conversation_key": conversation_key,
                    "streaming": bool(streaming),
                    "after_seq": resolved_after,
                },
            ))

        await autocommit(subscribe_fast)

    async def session_output_subscriptions(self, session_id: str) -> list[dict[str, Any]]:
        """The subscriptions of one Session whose binding is enabled."""
        s = _SUBSCRIPTIONS.c
        rows = await fetch_all(
            select(_SUBSCRIPTIONS)
            .join(_DEPLOYMENTS, _DEPLOYMENTS.c.deployment_id == s.deployment_id)
            .where(
                s.session_id == session_id, _DEPLOYMENTS.c.enabled,
                _DEPLOYMENTS.c.environment_name == self.environment_name,
            )
            .order_by(s.deployment_id)
        )
        return [_times(row, "created_at") for row in rows]

    async def list_output_subscriptions(
        self, *, after: tuple[str, str] | None = None, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """One page, in key order after ``after``, of the subscriptions with work.

        A subscription has work when its Session recorded output past its
        position, a shown question has ended in the runtime, its binding is
        disabled (``binding_enabled`` false), or its Session was deleted
        (``session_deleted``).
        """
        s = _SUBSCRIPTIONS.c
        output_past = (
            select(_SESSION_OUTPUT.c.seq)
            .where(
                _SESSION_OUTPUT.c.session_id == s.session_id,
                _SESSION_OUTPUT.c.seq > s.after_seq,
            )
            .exists()
        )
        statement = (
            select(
                _SUBSCRIPTIONS,
                _DEPLOYMENTS.c.enabled.label("binding_enabled"),
                _SESSIONS.c.deleted.label("session_deleted"),
            )
            .join(_DEPLOYMENTS, _DEPLOYMENTS.c.deployment_id == s.deployment_id)
            .join(_SESSIONS, _SESSIONS.c.session_id == s.session_id)
            .where(_DEPLOYMENTS.c.environment_name == self.environment_name)
            .where(or_(
                ~_DEPLOYMENTS.c.enabled, _SESSIONS.c.deleted, output_past,
                select(_INTERACTIONS.c.ref).where(
                    _INTERACTIONS.c.deployment_id == s.deployment_id,
                    _INTERACTIONS.c.session_id == s.session_id,
                    _INTERACTIONS.c.state == INTERACTION_OPEN,
                    _ended_channel_question(),
                ).exists(),
            ))
        )
        if after is not None:
            statement = statement.where(tuple_(s.deployment_id, s.session_id) > tuple_(*after))
        rows = await fetch_all(
            statement.order_by(s.deployment_id, s.session_id).limit(int(limit))
        )
        return [_times(row, "created_at") for row in rows]

    async def advance_output_subscription(
        self, *, deployment_id: str, session_id: str, expected_seq: int, sequence: int,
    ) -> bool:
        """Move the cursor from ``expected_seq``; concurrent projectors move it once."""
        s = _SUBSCRIPTIONS.c
        changed = await execute(
            update(_SUBSCRIPTIONS)
            .where(
                s.deployment_id == deployment_id,
                s.session_id == session_id,
                s.after_seq == int(expected_seq),
            )
            .values(after_seq=int(sequence))
        )
        return changed == 1

    async def remove_output_subscription(self, *, deployment_id: str, session_id: str) -> None:
        """End a binding's subscription to a Session, with the replies still waiting to complete."""

        async def end_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            o = _OUTBOX.c
            d_sub = (
                delete(_SUBSCRIPTIONS)
                .where(
                    _SUBSCRIPTIONS.c.deployment_id == deployment_id,
                    _SUBSCRIPTIONS.c.session_id == session_id,
                )
                .cte("d_sub")
            )
            d_out = (
                delete(_OUTBOX)
                .where(
                    o.deployment_id == deployment_id,
                    o.session_id == session_id,
                    o.state == _const(OUTBOX_PENDING),
                    o.next_attempt_at.is_(None),
                )
                .cte("d_out")
            )
            await conn.execute(select(literal(1)).add_cte(d_sub, d_out))
            return None

        if await autocommit(end_pg) is not _FALLBACK:
            return

        async def end(conn: AsyncConnection) -> None:
            await _end_subscription(conn, deployment_id, session_id)

        await transaction(end)

    # ── reply outbox ─────────────────────────────────────────────────────

    async def create_outbox_entry(
        self,
        *,
        deployment_id: str,
        channel_name: str,
        session_id: str,
        response_seq: int,
        response_id: str,
        reply_context: dict[str, Any],
        conversation_key: str | None = None,
        streaming: bool = False,
        due: bool = True,
    ) -> dict[str, Any]:
        """Idempotently create a reply's delivery row; return it.

        Identity is the destination binding, Session and reply, whatever made
        the runtime reply. A row created with ``due`` false has no
        ``next_attempt_at`` and waits for :meth:`complete_reply`. Projecting
        the same output again finds the same row and keeps its delivery state.
        """
        o = _OUTBOX.c
        values = {
            "outbox_id": uuid.uuid4().hex,
            "deployment_id": deployment_id,
            "session_id": session_id,
            "response_id": response_id,
            "response_seq": int(response_seq),
            "channel_name": channel_name,
            "conversation_key": conversation_key,
            "reply_context": dict(reply_context),
            "streaming": bool(streaming),
            "next_attempt_at": func.now() if due else None,
        }

        async def create_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            inserted = (
                await conn.execute(
                    pg_insert(_OUTBOX)
                    .values(**values)
                    .on_conflict_do_nothing(
                        index_elements=["deployment_id", "session_id", "response_id"]
                    )
                    .returning(*_OUTBOX.c)
                )
            ).first()
            if inserted is not None:
                view = _outbox_view(dict(inserted._mapping))
                assert view is not None
                return view
            row = (
                await conn.execute(
                    select(_OUTBOX).where(
                        o.deployment_id == deployment_id,
                        o.session_id == session_id,
                        o.response_id == response_id,
                    )
                )
            ).first()
            if row is None:
                return _FALLBACK
            view = _outbox_view(dict(row._mapping))
            assert view is not None
            return view

        pg_result = await autocommit(create_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def create(conn: AsyncConnection) -> dict[str, Any]:
            await insert_if_absent(
                conn, _OUTBOX, values,
                index_columns=("deployment_id", "session_id", "response_id"),
            )
            row = (await conn.execute(
                select(_OUTBOX).where(
                    o.deployment_id == deployment_id,
                    o.session_id == session_id,
                    o.response_id == response_id,
                ).with_for_update(read=True)
            )).one()
            view = _outbox_view(dict(row._mapping))
            assert view is not None
            return view

        return await transaction(create)

    async def complete_reply(
        self, *, deployment_id: str, session_id: str, response_id: str,
        reply_context: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Make a reply's waiting row due now that the reply is complete; the row, or ``None``.

        Only a ``PENDING`` row with no due time moves, so completing a reply
        twice, or one whose row a deliverer already holds, changes nothing.
        """
        o = _OUTBOX.c
        stmt = (
            update(_OUTBOX)
            .where(
                o.deployment_id == deployment_id,
                o.session_id == session_id,
                o.response_id == response_id,
                o.state == _const(OUTBOX_PENDING),
                o.next_attempt_at.is_(None),
            )
            .values(next_attempt_at=func.now(), updated_at=func.now())
        )
        if reply_context is not None:
            # Freeze the quote in the same write that makes this reply due.
            stmt = stmt.values(reply_context=reply_context)

        async def change_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (await conn.execute(stmt.returning(*_OUTBOX.c))).first()
            return None if row is None else _outbox_view(dict(row._mapping))

        pg_result = await autocommit(change_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def change(conn: AsyncConnection) -> dict[str, Any] | None:
            changed = await conn.execute(stmt)
            if changed.rowcount != 1:
                return None
            row = (await conn.execute(
                select(_OUTBOX).where(
                    _OUTBOX.c.deployment_id == deployment_id,
                    _OUTBOX.c.session_id == session_id,
                    _OUTBOX.c.response_id == response_id,
                )
            )).one()
            return _outbox_view(dict(row._mapping))

        return await transaction(change)

    async def discard_reply(
        self, *, deployment_id: str, session_id: str, response_id: str,
    ) -> bool:
        """Settle an empty reply while retaining its delivery identity.

        Only a waiting ``PENDING`` row moves. A delayed projector of its
        ``start`` then finds this terminal row instead of recreating a
        waiting row after the subscription passed the reply's ``finish``.
        """
        o = _OUTBOX.c
        changed = await execute(
            update(_OUTBOX).where(
                o.deployment_id == deployment_id,
                o.session_id == session_id,
                o.response_id == response_id,
                o.state == _const(OUTBOX_PENDING),
                o.next_attempt_at.is_(None),
            )
            .values(state=OUTBOX_DELIVERED, updated_at=func.now())
        )
        return changed == 1

    async def response_delivery_mode(
        self, *, session_id: str, response_id: str | None = None, deployment_id: str | None = None,
    ) -> ChannelReplyMode:
        mode, _ = await self.response_delivery(
            session_id=session_id, response_id=response_id, deployment_id=deployment_id,
        )
        return mode

    async def response_delivery(
        self, *, session_id: str, response_id: str | None = None, deployment_id: str | None = None,
    ) -> tuple[ChannelReplyMode, dict[str, Any] | None]:
        """Read the original inputs, never the binding's current policy.

        The session-scoped MCP address has no response id. Match its open
        response, falling back to unlinked inputs only before a start arrives.
        The delivery worker always checks the exact response, including on retry.
        """
        c, i = _INBOUND.c, _SESSION_INPUTS.c
        r, a = _SESSION_RESPONSES.c, _RESPONSE_INPUTS.c
        answers = and_(a.session_id == r.session_id, a.response_id == r.response_id)
        accepted = and_(i.session_id == a.session_id, i.input_id == a.input_id)
        link = and_(c.item_id == i.client_message_id, c.session_id == i.session_id, i.source == "channel")
        if deployment_id is not None:
            link = and_(link, c.deployment_id == deployment_id)
        # A background wake has a response but no input. Starting from the
        # response keeps a queued input out of that wake's MCP and delivery checks.
        fields = (i.seq.label("input_seq"), i.source, c.selection, c.recall_event_id, c.reply_context)
        query = (
            select(r.seq, r.origin, *fields)
            .select_from(_SESSION_RESPONSES)
            .outerjoin(_RESPONSE_INPUTS, answers)
            .outerjoin(_SESSION_INPUTS, accepted)
            .outerjoin(_INBOUND, link)
            .where(r.session_id == session_id)
        )
        if response_id is not None:
            rows = await fetch_all(query.where(r.response_id == response_id).order_by(i.seq.desc()))
        else:
            # Check both sides of admission in one snapshot. Otherwise an
            # input linked between reads could escape the recall check.
            pending = (
                select(literal(None), literal(None), *fields)
                .select_from(_SESSION_INPUTS).outerjoin(_INBOUND, link)
                .where(
                    i.session_id == session_id, i.response_id.is_(None),
                    i.state.in_(("pending", "delivered", "admitted")),
                )
            )
            candidates = query.where(r.status != "ended").union_all(pending).subquery()
            rows = await fetch_all(
                select(candidates).order_by(candidates.c.seq.desc(), candidates.c.input_seq.desc())
            )
            rows = [row for row in rows if row["seq"] is not None] or rows
        # A mixed reply may quote any of its inputs. A notice by itself
        # is private, but must not silence an unrelated new user request.
        if any(row["recall_event_id"] for row in rows) or (
            rows and all(row["source"] == CHANNEL_RECALL_SOURCE for row in rows)
        ):
            return "recalled", None
        # A reply can take several inputs. Only its own most recent group
        # input can supply a quote, even if another turn is already queued.
        for row in rows:
            if row["selection"] == "agent_decided":
                return "explicit", row["reply_context"]
        if not rows or rows[0]["seq"] is None:
            return "direct", None
        # An engine response starts without inputs. The runtime may add an
        # input while it is running, but the recorded origin stays fixed.
        if rows[0]["origin"] != "engine" and not any(row["source"] == "console" for row in rows):
            return "direct", None

        # ResponseStart fixes the policy boundary. The preceding channel turn
        # supplies neither a quote nor a recall for this independent work.
        policy = select(c.selection, c.selection_reason).where(c.session_id == session_id)
        if deployment_id is not None:
            policy = policy.where(c.deployment_id == deployment_id)
        previous = await fetch_one(
            policy.select_from(_SESSION_RESPONSES)
            .join(_RESPONSE_INPUTS, answers)
            .join(_SESSION_INPUTS, accepted)
            .join(_INBOUND, link)
            .where(
                r.session_id == session_id, r.seq < rows[0]["seq"],
                # A direct turn of unknown kind could be a group quote.
                # It cannot reset a known group rule.
                or_(
                    c.response_policy_mode.is_distinct_from("agent_decided"),
                    c.selection.is_not(None), c.selection_reason.is_not(None),
                ),
            )
            .order_by(r.seq.desc(), i.seq.desc())
            .limit(1)
        )
        if previous is None:
            # The subscription is live before the runtime takes the first
            # channel input. Keep the original destination's rule in that gap.
            s = _SUBSCRIPTIONS.c
            previous = await fetch_one(
                policy.join(_SUBSCRIPTIONS, and_(
                    s.session_id == c.session_id, s.deployment_id == c.deployment_id,
                ))
                .where(c.created_at <= s.created_at, c.reply_context.is_not(None))
                .order_by(c.created_at, c.item_id)
                .limit(1)
            )
        if previous and (
            previous["selection"] == "agent_decided" or previous["selection_reason"] == CHANNEL_GROUP_REPLY
        ):
            return "explicit", None
        return "direct", None

    async def get_outbox_by_response(
        self, *, deployment_id: str, session_id: str, response_id: str,
    ) -> dict[str, Any] | None:
        """Fetch one outbox row by its binding, Session, and reply id."""
        o = _OUTBOX.c
        row = await fetch_one(
            select(_OUTBOX).where(
                o.deployment_id == deployment_id,
                o.session_id == session_id,
                o.response_id == response_id,
            )
        )
        return _outbox_view(row)

    async def claim_outbox_for_delivery(
        self, outbox_id: str, *, owner: str, now: float | None = None,
    ) -> dict[str, Any] | None:
        """Lease a due row for delivery; return the leased row, or ``None``.

        Due means PENDING past its backoff, or SENDING with a lapsed lease (a
        deliverer that stopped). The transaction locks a due row only when no
        earlier reply of the Session to this binding is undelivered, then
        leases it before releasing that lock. Two replicas
        claiming one row: only one leases it. Every acquisition raises
        ``lease_generation``, and every settlement write matches ``(owner,
        generation)``, so a deliverer whose lease lapsed mid-flight cannot
        complete or fail the row once a successor owns it.
        """
        o = _OUTBOX.c

        async def change_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            eligible = (
                select(o.outbox_id)
                .where(
                    o.outbox_id == outbox_id,
                    _outbox_due(now),
                    _outbox_head(),
                    o.deployment_id.in_(self._owned_deployments()),
                )
                .with_for_update()
                .cte("eligible")
            )
            row = (
                await conn.execute(
                    update(_OUTBOX)
                    .where(o.outbox_id == eligible.c.outbox_id, _outbox_due(now))
                    .values(
                        state=OUTBOX_SENDING,
                        lease_owner=owner,
                        lease_expires_at=_after(now, _OUTBOX_LEASE_SECONDS),
                        lease_generation=o.lease_generation + 1,
                        next_attempt_at=None,
                        updated_at=func.now(),
                    )
                    .returning(*_OUTBOX.c)
                )
            ).first()
            return None if row is None else _outbox_view(dict(row._mapping))

        pg_result = await autocommit(change_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def change(conn: AsyncConnection) -> dict[str, Any] | None:
            eligible = (await conn.execute(
                select(o.outbox_id)
                .where(
                    o.outbox_id == outbox_id, _outbox_due(now), _outbox_head(),
                    o.deployment_id.in_(self._owned_deployments()),
                )
                .with_for_update()
            )).first()
            if eligible is None:
                return None
            changed = await conn.execute(
                update(_OUTBOX)
                .where(o.outbox_id == outbox_id, _outbox_due(now))
                .values(
                    state=OUTBOX_SENDING,
                    lease_owner=owner,
                    lease_expires_at=_after(now, _OUTBOX_LEASE_SECONDS),
                    lease_generation=o.lease_generation + 1,
                    next_attempt_at=None,
                    updated_at=func.now(),
                )
            )
            if changed.rowcount != 1:
                return None
            row = (await conn.execute(
                select(_OUTBOX).where(_OUTBOX.c.outbox_id == outbox_id)
            )).one()
            return _outbox_view(dict(row._mapping))

        return await transaction(change)

    async def renew_outbox_lease(
        self, outbox_id: str, *, owner: str, generation: int, now: float | None = None,
    ) -> bool:
        """Heartbeat for a long-lived (streaming) delivery session."""
        changed = await execute(
            update(_OUTBOX)
            .where(_leased(outbox_id, owner, generation))
            .values(lease_expires_at=_after(now, _OUTBOX_LEASE_SECONDS))
        )
        return changed == 1

    async def mark_stream_started(self, outbox_id: str, *, owner: str, generation: int) -> bool:
        """Record that a streaming delivery opened the reply on the platform.

        A delivery that resumes after this continues the reply instead of
        opening a second one.
        """
        changed = await execute(
            update(_OUTBOX)
            .where(_leased(outbox_id, owner, generation), _OUTBOX.c.stream_started.is_(False))
            .values(stream_started=True, updated_at=func.now())
        )
        return changed == 1

    async def record_delivery_aliases(
        self,
        outbox_id: str,
        *,
        owner: str,
        generation: int,
        aliases: list[str],
        interaction: dict[str, Any] | None = None,
    ) -> bool:
        """Persist what a successful delivery created, before the row is marked DELIVERED.

        In one transaction under the delivery lease: the platform message
        aliases on the row, each alias as a reply target of the row's
        conversation (``channel_aliases``), and, when the delivery showed a
        question (``interaction``: ``ref``, ``interaction_id``, ``view``), the
        record of that question. A deliverer that dies afterwards leaves all
        of them for its successor, which sees the aliases as idempotency
        evidence (update-instead-of-create); a deliverer that dies before
        leaves none, and the question was never recorded as shown. Returns
        ``False`` when another deliverer holds the lease.
        """
        recorded = list(dict.fromkeys(str(alias) for alias in aliases))
        o = _OUTBOX.c
        upd_stmt = (
            update(_OUTBOX)
            .where(_leased(outbox_id, owner, generation))
            .values(delivery_aliases=recorded, updated_at=func.now())
        )
        if interaction is None and not recorded:
            return await execute(upd_stmt) == 1

        async def record(conn: AsyncConnection) -> bool:
            if conn.dialect.update_returning:
                leased = (
                    await conn.execute(
                        upd_stmt.returning(
                            o.deployment_id, o.session_id, o.conversation_key,
                            o.channel_name, o.reply_context,
                        )
                    )
                ).first()
            else:
                changed = await conn.execute(upd_stmt)
                leased = (await conn.execute(
                    select(
                        o.deployment_id, o.session_id, o.conversation_key,
                        o.channel_name, o.reply_context,
                    ).where(o.outbox_id == outbox_id)
                )).first() if changed.rowcount == 1 else None
            if leased is None:
                return False
            ref: str | None = None
            if interaction is not None:
                ref = str(interaction["ref"])
                await conn.execute(insert_if_absent_primary_key(
                    conn, _INTERACTIONS,
                    {
                        "deployment_id": leased.deployment_id,
                        "ref": ref,
                        "session_id": leased.session_id,
                        "interaction_id": str(interaction["interaction_id"]),
                        "conversation_key": leased.conversation_key,
                        "channel_name": leased.channel_name,
                        "reply_context": leased.reply_context,
                        "view": dict(interaction["view"]),
                    },
                ))
            if recorded:
                values = [
                    {
                        "deployment_id": leased.deployment_id,
                        "alias": alias,
                        "conversation_key": leased.conversation_key,
                        "session_id": leased.session_id,
                        "interaction_ref": ref,
                        "question_index": 0 if ref is not None else None,
                    }
                    for alias in recorded
                ]
                await conn.execute(upsert_primary_key(
                    conn, _ALIASES, values,
                    update_columns=("conversation_key", "session_id"),
                    update_values={
                        # Receipts without a question retain the question already shown.
                        "interaction_ref": func.coalesce(ref, _ALIASES.c.interaction_ref),
                        "question_index": func.coalesce(
                            0 if ref is not None else None, _ALIASES.c.question_index,
                        ),
                    },
                ))
            return True

        return await transaction(record)

    async def mark_outbox_delivered(
        self, outbox_id: str, *, owner: str, generation: int
    ) -> bool:
        """Move SENDING → DELIVERED for the exact lease holder."""
        changed = await execute(
            update(_OUTBOX)
            .where(_leased(outbox_id, owner, generation))
            .values(
                state=OUTBOX_DELIVERED,
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=None,
                updated_at=func.now(),
            )
        )
        return changed == 1

    async def record_outbox_failure(
        self,
        outbox_id: str,
        *,
        owner: str,
        generation: int,
        error: str,
        backoff: Sequence[float],
        retry: bool = True,
        now: float | None = None,
    ) -> str | None:
        """Record a failed attempt for the exact lease holder; return the row's new state.

        ``backoff`` is the wait before each retry. While retries remain the row
        returns to PENDING, due after the next wait; afterwards, or at once
        when ``retry`` is false, it is DEAD. The count of failed attempts and
        the choice are made in the statement, from the stored count, so the
        budget holds across deliverers and restarts. The lease is released
        either way: no deliverer holds a row while it waits. ``None`` when
        another deliverer holds the lease.
        """
        o = _OUTBOX.c
        retries = len(backoff) if retry else 0
        values: dict[str, Any] = {
            "attempts": o.attempts + 1,
            "last_error": str(error)[:500],
            "lease_owner": None,
            "lease_expires_at": None,
            "updated_at": func.now(),
        }
        if retries:
            values["state"] = case((o.attempts < retries, OUTBOX_PENDING), else_=OUTBOX_DEAD)
            values["next_attempt_at"] = case(
                *((o.attempts == index, _after(now, wait)) for index, wait in enumerate(backoff)),
                else_=None,
            )
        else:
            values["state"] = OUTBOX_DEAD
            values["next_attempt_at"] = None

        stmt = (
            update(_OUTBOX)
            .where(_leased(outbox_id, owner, generation))
            .ordered_values(
                *((name, value) for name, value in values.items() if name != "attempts"),
                ("attempts", values["attempts"]),
            )
        )

        async def fail_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.update_returning:
                return _FALLBACK
            row = (await conn.execute(stmt.returning(_OUTBOX.c.state))).first()
            return None if row is None else str(row[0])

        pg_result = await autocommit(fail_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def fail(conn: AsyncConnection) -> str | None:
            changed = await conn.execute(stmt)
            if changed.rowcount != 1:
                return None
            return str((await conn.execute(
                select(_OUTBOX.c.state).where(_OUTBOX.c.outbox_id == outbox_id)
            )).scalar_one())

        return await transaction(fail)

    async def release_outbox_lease(self, outbox_id: str, *, owner: str, generation: int) -> bool:
        """Hand a delivery back without counting a failure; it is due again at once."""
        changed = await execute(
            update(_OUTBOX)
            .where(_leased(outbox_id, owner, generation))
            .values(
                state=OUTBOX_PENDING,
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=func.now(),
                updated_at=func.now(),
            )
        )
        return changed == 1

    async def list_pending_outbox(
        self,
        *,
        limit: int = 50,
        now: float | None = None,
        deployment_id: str | None = None,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Due rows that are first in their Session's order, longest due first.

        ``deployment_id`` and ``session_id`` narrow the read to one binding's
        deliveries of one Session. A row waiting behind an earlier undelivered
        reply is not listed, so it cannot take the place of a row that can be
        delivered. The caller must lease each row through
        :meth:`claim_outbox_for_delivery` before delivering it.
        """
        o = _OUTBOX.c
        due_at = case(
            (o.state == _const(OUTBOX_PENDING), o.next_attempt_at), else_=o.lease_expires_at,
        )
        statement = select(_OUTBOX).where(
            _outbox_due(now), _outbox_head(), o.deployment_id.in_(self._owned_deployments()),
        )
        if deployment_id is not None:
            statement = statement.where(o.deployment_id == deployment_id)
        if session_id is not None:
            statement = statement.where(o.session_id == session_id)
        rows = await fetch_all(
            statement.order_by(due_at, o.outbox_id).limit(int(limit))
        )
        return [view for view in map(_outbox_view, rows) if view is not None]


    # ── reply-chain aliases ──────────────────────────────────────────────

    async def link_alias(
        self, *, deployment_id: str, existing_alias: str, new_alias: str
    ) -> dict[str, Any] | None:
        """Attach a late-materialized platform id to an existing chain.

        Post-delivery alias enrichment (docs/channel-spine.md): some
        platforms mint the quotable message id only after the delivery ack;
        the provider observes the correlation and the spine records it here.
        The new alias copies the chain of ``existing_alias`` in one transaction,
        so an enrichment can only attach to a chain a delivery receipt already
        anchored, never create one, and redeliveries and replica races
        converge on the same row. ``None`` when the anchor is not recorded.
        """
        a = _ALIASES.c

        async def link_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            anchor = (
                select(
                    a.conversation_key,
                    a.session_id,
                    a.interaction_ref,
                    a.question_index,
                )
                .where(a.deployment_id == deployment_id, a.alias == str(existing_alias))
                .cte("anchor")
            )
            stmt = (
                pg_insert(_ALIASES)
                .from_select(
                    [
                        "deployment_id",
                        "alias",
                        "conversation_key",
                        "session_id",
                        "interaction_ref",
                        "question_index",
                    ],
                    select(
                        literal(deployment_id, a.deployment_id.type),
                        literal(str(new_alias), a.alias.type),
                        anchor.c.conversation_key,
                        anchor.c.session_id,
                        anchor.c.interaction_ref,
                        anchor.c.question_index,
                    ),
                )
            )
            upsert_stmt = stmt.on_conflict_do_update(
                index_elements=["deployment_id", "alias"],
                set_={
                    "conversation_key": stmt.excluded.conversation_key,
                    "session_id": stmt.excluded.session_id,
                    "interaction_ref": func.coalesce(
                        stmt.excluded.interaction_ref, a.interaction_ref
                    ),
                    "question_index": func.coalesce(
                        stmt.excluded.question_index, a.question_index
                    ),
                },
            ).returning(*_ALIASES.c)
            row = (await conn.execute(upsert_stmt)).first()
            return None if row is None else _alias_view(dict(row._mapping))

        pg_result = await autocommit(link_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def link(conn: AsyncConnection) -> dict[str, Any] | None:
            anchor = (await conn.execute(
                select(_ALIASES).where(
                    a.deployment_id == deployment_id, a.alias == str(existing_alias),
                )
            )).first()
            if anchor is None:
                return None
            values = {
                "deployment_id": deployment_id,
                "alias": str(new_alias),
                "conversation_key": anchor.conversation_key,
                "session_id": anchor.session_id,
                "interaction_ref": anchor.interaction_ref,
                "question_index": anchor.question_index,
            }
            await conn.execute(upsert_primary_key(
                conn, _ALIASES, values,
                update_columns=("conversation_key", "session_id"),
                update_values={
                    "interaction_ref": func.coalesce(anchor.interaction_ref, a.interaction_ref),
                    "question_index": func.coalesce(anchor.question_index, a.question_index),
                },
            ))
            row = (await conn.execute(select(_ALIASES).where(
                a.deployment_id == deployment_id, a.alias == str(new_alias),
            ))).one()
            return _alias_view(dict(row._mapping))

        return await transaction(link)

    async def record_question_aliases(
        self,
        *,
        deployment_id: str,
        aliases: list[str],
        conversation_key: str | None,
        session_id: str,
        interaction_ref: str,
        question_index: int,
    ) -> None:
        """Make a follow-up question's message a reply target for that question."""
        recorded = list(dict.fromkeys(str(alias) for alias in aliases))
        if not recorded:
            return
        values = [
            {
                "deployment_id": deployment_id,
                "alias": alias,
                "conversation_key": conversation_key,
                "session_id": session_id,
                "interaction_ref": interaction_ref,
                "question_index": int(question_index),
            }
            for alias in recorded
        ]

        async def record(conn: AsyncConnection) -> None:
            await conn.execute(upsert_primary_key(
                conn, _ALIASES, values,
                update_columns=("conversation_key", "session_id", "interaction_ref", "question_index"),
            ))

        await autocommit(record)

    async def resolve_alias(
        self, *, deployment_id: str, alias: str
    ) -> dict[str, Any] | None:
        """The conversation chain a delivered platform alias belongs to."""
        return _alias_view(await fetch_one(select(_ALIASES).where(
            _ALIASES.c.deployment_id == deployment_id, _ALIASES.c.alias == str(alias),
        )))

    # ── questions a channel showed ───────────────────────────────────────

    async def close_ended_channel_questions(self, *, deployment_id: str, session_id: str) -> None:
        """Close shown questions the runtime withdrew, expired or answered elsewhere."""
        i = _INTERACTIONS.c
        await execute(update(_INTERACTIONS).where(
            i.deployment_id == deployment_id, i.session_id == session_id,
            i.state == INTERACTION_OPEN, _ended_channel_question(),
        ).values(state=INTERACTION_CLOSED, updated_at=func.now()))

    async def get_channel_interaction(
        self, *, deployment_id: str, ref: str
    ) -> dict[str, Any] | None:
        """One shown question with its answers so far (``answers``, by question)."""
        i, a = _INTERACTIONS.c, _ANSWERS.c

        async def read_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            answers_sub = (
                select(
                    func.coalesce(
                        func.json_agg(
                            pg_aggregate_order_by(
                                func.json_build_object(
                                    "row",
                                    a.answer_row,
                                    "choice",
                                    a.choice,
                                    "participant",
                                    a.participant,
                                    "question_index",
                                    a.question_index,
                                ),
                                a.question_index,
                            )
                        ),
                        func.json_build_array(),
                    )
                )
                .where(a.deployment_id == i.deployment_id, a.ref == i.ref)
                .scalar_subquery()
                .label("answers")
            )
            row = (
                await conn.execute(
                    select(_INTERACTIONS, answers_sub).where(
                        i.deployment_id == deployment_id, i.ref == ref
                    )
                )
            ).first()
            if row is None:
                return None
            mapping = dict(row._mapping)
            answers = list(mapping.pop("answers") or [])
            return {
                **_times(mapping, "created_at", "updated_at"),
                "answers": answers,
            }

        pg_result = await autocommit(read_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def read(conn: AsyncConnection) -> dict[str, Any] | None:
            row = (await conn.execute(
                select(_INTERACTIONS)
                .where(i.deployment_id == deployment_id, i.ref == ref)
                .with_for_update(read=True)
            )).first()
            if row is None:
                return None
            answers = (await conn.execute(
                select(a.answer_row, a.choice, a.participant, a.question_index)
                .where(a.deployment_id == deployment_id, a.ref == ref)
                .order_by(a.question_index)
            )).all()
            return {
                **_times(dict(row._mapping), "created_at", "updated_at"),
                "answers": [
                    {"row": answer.answer_row, "choice": answer.choice,
                     "participant": answer.participant, "question_index": answer.question_index}
                    for answer in answers
                ],
            }

        return await transaction(read)

    @staticmethod
    def _answer_values(
        deployment_id: str, ref: str, question_index: int, answer: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "deployment_id": deployment_id,
            "ref": ref,
            "question_index": int(question_index),
            "answer_row": dict(answer.get("row") or {}),
            "choice": answer.get("choice"),
            "participant": answer.get("participant"),
        }

    async def record_channel_answer(
        self,
        *,
        deployment_id: str,
        ref: str,
        question_index: int,
        answer: dict[str, Any],
    ) -> bool:
        """Keep one question's answer and move to the next question.

        The move matches the question number, so of two people answering the
        same question one answer is kept and the other returns ``False``.
        """
        i = _INTERACTIONS.c
        ans_vals = self._answer_values(deployment_id, ref, question_index, answer)

        async def keep_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            moved = (
                update(_INTERACTIONS)
                .where(
                    i.deployment_id == deployment_id,
                    i.ref == ref,
                    i.state == INTERACTION_OPEN,
                    i.question_index == int(question_index),
                )
                .values(question_index=i.question_index + 1, updated_at=func.now())
                .returning(i.deployment_id, i.ref)
                .cte("moved")
            )
            cols = [k for k in ans_vals if k not in ("deployment_id", "ref")]
            ins = (
                insert(_ANSWERS)
                .from_select(
                    ["deployment_id", "ref", *cols],
                    select(
                        moved.c.deployment_id,
                        moved.c.ref,
                        *(_pg_col_expr(_ANSWERS, k, ans_vals[k]) for k in cols),
                    ),
                )
                .returning(_ANSWERS.c.question_index)
            )
            return (await conn.execute(ins)).first() is not None

        pg_result = await autocommit(keep_pg)
        if pg_result is not _FALLBACK:
            return bool(pg_result)

        async def keep(conn: AsyncConnection) -> bool:
            moved = (await conn.execute(
                update(_INTERACTIONS)
                .where(
                    i.deployment_id == deployment_id,
                    i.ref == ref,
                    i.state == INTERACTION_OPEN,
                    i.question_index == int(question_index),
                )
                .values(question_index=i.question_index + 1, updated_at=func.now())
            )).rowcount
            if moved != 1:
                return False
            await conn.execute(insert(_ANSWERS).values(**ans_vals))
            return True

        return await transaction(keep)

    async def stage_channel_answer(
        self,
        *,
        deployment_id: str,
        ref: str,
        item_id: str,
        question_index: int,
        answer: dict[str, Any],
    ) -> bool:
        """Claim the last question's answer for one inbound item, before the engine sees it.

        One item wins; a re-drive of that same item finds its own claim
        (``answering_item``).
        """
        i = _INTERACTIONS.c
        ans_vals = self._answer_values(deployment_id, ref, question_index, answer)

        async def stage_pg(conn: AsyncConnection) -> Any:
            if conn.dialect.name != "postgresql":
                return _FALLBACK
            claimed = (
                update(_INTERACTIONS)
                .where(
                    i.deployment_id == deployment_id,
                    i.ref == ref,
                    i.state == INTERACTION_OPEN,
                    i.question_index == int(question_index),
                    i.answering_item.is_(None),
                )
                .values(answering_item=item_id, updated_at=func.now())
                .returning(i.deployment_id, i.ref)
                .cte("claimed")
            )
            cols = [k for k in ans_vals if k not in ("deployment_id", "ref")]
            ins = (
                insert(_ANSWERS)
                .from_select(
                    ["deployment_id", "ref", *cols],
                    select(
                        claimed.c.deployment_id,
                        claimed.c.ref,
                        *(_pg_col_expr(_ANSWERS, k, ans_vals[k]) for k in cols),
                    ),
                )
                .returning(_ANSWERS.c.question_index)
            )
            return (await conn.execute(ins)).first() is not None

        pg_result = await autocommit(stage_pg)
        if pg_result is not _FALLBACK:
            return bool(pg_result)

        async def stage(conn: AsyncConnection) -> bool:
            claimed = (await conn.execute(
                update(_INTERACTIONS)
                .where(
                    i.deployment_id == deployment_id,
                    i.ref == ref,
                    i.state == INTERACTION_OPEN,
                    i.question_index == int(question_index),
                    i.answering_item.is_(None),
                )
                .values(answering_item=item_id, updated_at=func.now())
            )).rowcount
            if claimed != 1:
                return False
            await conn.execute(insert(_ANSWERS).values(**ans_vals))
            return True

        return await transaction(stage)

    async def settle_channel_interaction(
        self, *, deployment_id: str, ref: str, state: str,
    ) -> bool:
        """End a shown question; only an OPEN one moves."""
        if state not in {INTERACTION_ANSWERED, INTERACTION_CLOSED}:
            raise ValueError(f"not a settled channel interaction state: {state!r}")
        i = _INTERACTIONS.c
        changed = await execute(
            update(_INTERACTIONS)
            .where(i.deployment_id == deployment_id, i.ref == ref, i.state == INTERACTION_OPEN)
            .values(state=state, updated_at=func.now())
        )
        return changed == 1

    # ── participant account links ────────────────────────────────────────

    async def list_account_links(self, deployment_id: str) -> list[dict[str, Any]]:
        """One binding's links, by participant."""
        rows = await fetch_all(
            select(_LINKS)
            .where(_LINKS.c.deployment_id == deployment_id)
            .order_by(_LINKS.c.participant)
        )
        return [_times(row, "linked_at") for row in rows]

    async def get_account_link(
        self, *, deployment_id: str, participant: str,
    ) -> dict[str, Any] | None:
        row = await fetch_one(select(_LINKS).where(
            _LINKS.c.deployment_id == deployment_id, _LINKS.c.participant == participant,
        ))
        return None if row is None else _times(row, "linked_at")

    async def put_account_link(
        self, *, deployment_id: str, participant: str, user_id: str, linked_by: str,
    ) -> dict[str, Any]:
        """Link a participant to an account, replacing any earlier link.

        Messages already admitted keep the account they captured; the link
        decides only messages whose first drive is still ahead.
        """
        async def put_pg(conn: AsyncConnection) -> Any:
            if not conn.dialect.insert_returning:
                return _FALLBACK
            stmt = upsert_primary_key(
                conn,
                _LINKS,
                {
                    "deployment_id": deployment_id,
                    "participant": participant,
                    "user_id": user_id,
                    "linked_by": linked_by,
                },
                update_columns=("user_id", "linked_by"),
                update_values={"linked_at": func.now()},
            ).returning(*_LINKS.c)
            row = (await conn.execute(stmt)).one()
            return _times(dict(row._mapping), "linked_at")

        pg_result = await autocommit(put_pg)
        if pg_result is not _FALLBACK:
            return pg_result

        async def put(conn: AsyncConnection) -> dict[str, Any]:
            await conn.execute(upsert_primary_key(
                conn, _LINKS,
                {"deployment_id": deployment_id, "participant": participant,
                 "user_id": user_id, "linked_by": linked_by},
                update_columns=("user_id", "linked_by"),
                update_values={"linked_at": func.now()},
            ))
            row = (await conn.execute(select(_LINKS).where(
                _LINKS.c.deployment_id == deployment_id, _LINKS.c.participant == participant,
            ))).one()
            return _times(dict(row._mapping), "linked_at")

        return await transaction(put)

    async def delete_account_link(self, *, deployment_id: str, participant: str) -> bool:
        removed = await execute(delete(_LINKS).where(
            _LINKS.c.deployment_id == deployment_id, _LINKS.c.participant == participant,
        ))
        return removed == 1

    async def list_recent_inbound_for_deployment(
        self, deployment_id: str, *, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Recent inbound delivery summaries for one Deployment, newest first."""
        wid = str(deployment_id or "").strip()
        if not wid:
            return []
        bounded_limit = max(1, min(int(limit), 200))
        t = _INBOUND.c
        rows = await fetch_all(
            select(
                t.item_id,
                t.deployment_id,
                t.dedup_key,
                t.channel_name,
                t.state,
                t.attempts,
                t.session_id,
                t.resolved_conversation_key,
                t.participant,
                t.execution_user_id,
                t.binding_revision,
                t.recall_timestamp,
                t.last_error,
                t.ignored_reason,
                t.provider_ignore_reason,
                t.created_at,
                t.updated_at,
            )
            .where(t.deployment_id == wid)
            .order_by(t.created_at.desc(), t.updated_at.desc())
            .limit(bounded_limit)
        )
        return [_times(row, "created_at", "updated_at") for row in rows]
