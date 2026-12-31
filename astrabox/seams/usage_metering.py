"""Usage metering seam — vendor-neutral event contract and sink registry.

The community base emits NO billable usage records: open-source local
deployments run with :class:`NoopUsageMeteringSink` at zero runtime cost and
with no change in behavior. A downstream deployment that needs usage telemetry
(for quota accounting, chargeback, or metering pipelines) plugs a concrete
:class:`UsageMeteringSink` via :func:`register_usage_metering_sink` or the
``astrabox.providers.usage_metering`` entry-point group.

FAIL-OPEN: usage metering is an observability / accounting layer, not a
security gate. A sink that RAISES during :func:`emit_usage_event` is logged
and swallowed so a metering outage never blocks sandbox or conversation
execution.

Every :class:`UsageEvent` carries a deterministic ``event_id`` so downstream
sinks can deduplicate retries and replays idempotently.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Mapping, Protocol, runtime_checkable

from astrabox.common.logger.logger_factory import get_logger

logger = get_logger(__name__)

ENTRY_POINT_GROUP = "astrabox.providers.usage_metering"

USAGE_KIND_SANDBOX_RUNTIME_SECONDS = "sandbox_runtime_seconds"
USAGE_KIND_LLM_USAGE = "llm_usage"
USAGE_KIND_API_REQUEST = "api_request"

USAGE_KINDS = frozenset(
    {
        USAGE_KIND_SANDBOX_RUNTIME_SECONDS,
        USAGE_KIND_LLM_USAGE,
        USAGE_KIND_API_REQUEST,
    }
)

UsageKind = Literal["sandbox_runtime_seconds", "llm_usage", "api_request"]


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def build_usage_event_id(kind: str, *parts: object) -> str:
    """Derive a deterministic idempotency key for a logical usage event."""
    normalized_kind = str(kind or "").strip()
    payload = "\x00".join(
        [normalized_kind, *("" if part is None else str(part) for part in parts)]
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
    return f"uev_{digest}"


@dataclass(frozen=True)
class UsageEvent:
    """Vendor-neutral, idempotent usage event emitted by runtime lifecycle hooks."""

    event_id: str
    occurred_at: str
    user_id: str
    kind: UsageKind
    quantity: float
    unit: str
    org_id: str | None = None
    session_id: str | None = None
    sandbox_id: str | None = None
    agent_id: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not str(self.event_id or "").strip():
            raise ValueError("usage event requires a non-empty event_id")
        if not str(self.occurred_at or "").strip():
            raise ValueError("usage event requires a non-empty occurred_at timestamp")
        if self.kind not in USAGE_KINDS:
            raise ValueError(
                f"unknown usage event kind {self.kind!r}; expected one of {sorted(USAGE_KINDS)}"
            )
        if not str(self.unit or "").strip():
            raise ValueError("usage event requires a non-empty unit")
        if isinstance(self.quantity, bool):
            raise ValueError("usage event quantity must be a number, not bool")
        numeric_quantity = float(self.quantity)
        if not math.isfinite(numeric_quantity) or numeric_quantity < 0.0:
            raise ValueError(
                f"usage event quantity must be finite and non-negative; got {self.quantity!r}"
            )
        object.__setattr__(self, "quantity", numeric_quantity)


@runtime_checkable
class UsageMeteringSink(Protocol):
    """Contract implemented by deployment-supplied usage metering sinks."""

    async def emit(self, event: UsageEvent) -> None:
        """Consume one idempotent :class:`UsageEvent`."""
        ...


class NoopUsageMeteringSink:
    """Default sink: discards every event with no I/O or allocation overhead."""

    async def emit(self, event: UsageEvent) -> None:
        return None


_DEFAULT_SINK: UsageMeteringSink = NoopUsageMeteringSink()
_sink: UsageMeteringSink = _DEFAULT_SINK


def register_usage_metering_sink(sink: UsageMeteringSink) -> None:
    """Install the deployment's usage metering sink (last registration wins)."""
    global _sink
    if not isinstance(sink, UsageMeteringSink):
        raise RuntimeError(
            "usage metering sink must satisfy UsageMeteringSink; got "
            f"{type(sink).__name__}"
        )
    _sink = sink
    logger.info("usage metering sink registered: %s", type(sink).__name__)


def get_usage_metering_sink() -> UsageMeteringSink:
    """Return the currently registered usage metering sink."""
    return _sink


def reset_usage_metering_sink() -> None:
    """Restore the default :class:`NoopUsageMeteringSink` (test hygiene)."""
    global _sink
    _sink = _DEFAULT_SINK


def is_usage_metering_enabled() -> bool:
    """Return True only when a non-noop sink is registered in this process."""
    return _sink is not _DEFAULT_SINK and not isinstance(_sink, NoopUsageMeteringSink)


async def emit_usage_event(event: UsageEvent) -> None:
    """Deliver ``event`` to the active sink, logging and swallowing sink errors."""
    if not is_usage_metering_enabled():
        return
    try:
        await _sink.emit(event)
    except Exception:
        logger.warning(
            "usage metering sink raised for event_id=%s kind=%s user=%s — continuing",
            event.event_id,
            event.kind,
            event.user_id,
            exc_info=True,
        )
