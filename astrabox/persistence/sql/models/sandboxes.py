"""Sandbox capacity reservations, inventory and startup allocations."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKeyConstraint, Index, func, text
from sqlalchemy.orm import Mapped, mapped_column

from astrabox.persistence.sql.base import Base
from astrabox.persistence.sql.schema import (
    MYSQL_TABLE_OPTIONS,
    EmptyListDefault,
    boolean_checks,
    string_list_check,
)
from astrabox.persistence.sql.types import KeyText, StringList, payload_text


class SandboxCapacity(Base):
    """One Environment's quota ledger for a sandbox backend.

    Admitting a reservation and folding in an inventory both hold this row's
    lock, so two replicas that each see room for one more box cannot both
    take it. Reserving, settling and releasing one box touch only that box's
    reservation row.
    """

    __tablename__ = "sandbox_capacity"
    __table_args__ = (
        MYSQL_TABLE_OPTIONS,
    )

    backend: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    environment_name: Mapped[str] = mapped_column(
        KeyText(128), primary_key=True
    )
    #: When the inventory the ledger holds was taken; null until the first one.
    inventory_at: Mapped[datetime | None]


class SandboxReservation(Base):
    """Room taken on one target and backend for a box its inventory does not charge yet."""

    __tablename__ = "sandbox_reservations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["backend", "environment_name"],
            ["sandbox_capacity.backend", "sandbox_capacity.environment_name"],
            name="fk_sandbox_reservations_capacity", ondelete="CASCADE",
        ),
        CheckConstraint(
            "(state = 'creating' AND sandbox_id IS NULL AND box_created_at IS NULL) "
            "OR (state = 'created' AND sandbox_id IS NOT NULL AND box_created_at IS NOT NULL)",
            name="state",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    backend: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    environment_name: Mapped[str] = mapped_column(
        KeyText(128), primary_key=True
    )
    reservation_key: Mapped[str] = mapped_column(KeyText(512), primary_key=True)
    state: Mapped[str] = mapped_column(payload_text())
    cpu_millicores: Mapped[int] = mapped_column(BigInteger)
    memory_bytes: Mapped[int] = mapped_column(BigInteger)
    #: Why the box is created: a conversation's own box, a shared box, a pool member, a resume.
    reason: Mapped[str] = mapped_column(payload_text())
    session_id: Mapped[str | None] = mapped_column(payload_text())
    assignment_id: Mapped[str] = mapped_column(payload_text())
    sandbox_id: Mapped[str | None] = mapped_column(payload_text())
    reserved_at: Mapped[datetime] = mapped_column(server_default=func.now())
    #: When the box's create or resume answered.
    box_created_at: Mapped[datetime | None]


class SandboxInventoryBox(Base):
    """One box in the target and backend's last inventory, and its charge.

    Each inventory replaces the backend's rows, so the table holds only the
    boxes the backend still lists.
    """

    __tablename__ = "sandbox_inventory"
    __table_args__ = (
        ForeignKeyConstraint(
            ["backend", "environment_name"],
            ["sandbox_capacity.backend", "sandbox_capacity.environment_name"],
            name="fk_sandbox_inventory_capacity", ondelete="CASCADE",
        ),
        *boolean_checks("released"),
        MYSQL_TABLE_OPTIONS,
    )

    backend: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    environment_name: Mapped[str] = mapped_column(
        KeyText(128), primary_key=True
    )
    sandbox_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    #: What the box was created with; a released box holds none of it.
    cpu_millicores: Mapped[int] = mapped_column(BigInteger)
    memory_bytes: Mapped[int] = mapped_column(BigInteger)
    #: Paused and released by its backend: it holds nothing until its resume is reserved.
    released: Mapped[bool]
    state: Mapped[str] = mapped_column(payload_text())
    session_id: Mapped[str | None] = mapped_column(payload_text())


class PreparedWorkspace(Base):
    """Durable lifecycle ledger for unclaimed prewarmed conversation workspaces.

    Recorded before creating the box so failed warmups, cancelled tasks, idle
    expirations, pool retirements, and late-binding reassignments can reclaim
    backing workspace storage without racing a concurrent Session claim.
    """

    __tablename__ = "prepared_workspaces"
    __table_args__ = (
        Index("ix_prepared_workspaces_sandbox", "sandbox_backend", "sandbox_id"),
        Index(
            "ix_prepared_workspaces_reclaim",
            "environment_name",
            "state",
            "next_reclaim_at",
        ),
        Index(
            "ix_prepared_workspaces_pool_state",
            "environment_name",
            "pool_name",
            "state",
        ),
        CheckConstraint(
            "state IN ('provisioning', 'ready', 'claimed', 'reclaiming', 'pending_reclaim', 'reclaimed', 'owned_skipped')",
            name="state",
        ),
        CheckConstraint(
            "(state = 'claimed') = (claimed_session_id IS NOT NULL)",
            name="claimed_session",
        ),
        CheckConstraint(
            "(state = 'reclaimed') = (reclaimed_at IS NOT NULL)",
            name="reclaimed_at",
        ),
        string_list_check("storage_subpaths"),
        string_list_check("box_paths"),
        MYSQL_TABLE_OPTIONS,
    )

    workspace_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    environment_name: Mapped[str] = mapped_column(KeyText(128))
    pool_name: Mapped[str] = mapped_column(KeyText(128))
    sandbox_backend: Mapped[str] = mapped_column(KeyText(128))
    storage_provider: Mapped[str] = mapped_column(KeyText(128))
    slot_id: Mapped[str] = mapped_column(KeyText(128))
    assignment_id: Mapped[str] = mapped_column(KeyText(128))
    sandbox_id: Mapped[str | None] = mapped_column(KeyText(128))
    storage_subpaths: Mapped[list[str]] = mapped_column(
        StringList(), server_default=EmptyListDefault(text_array=True)
    )
    box_paths: Mapped[list[str]] = mapped_column(
        StringList(), server_default=EmptyListDefault(text_array=True)
    )
    state: Mapped[str] = mapped_column(KeyText(32))
    claimed_session_id: Mapped[str | None] = mapped_column(KeyText(128))
    claimed_at: Mapped[datetime | None]
    reclaim_owner: Mapped[str | None] = mapped_column(KeyText(128))
    reclaim_lease_expires_at: Mapped[datetime | None]
    reclaim_attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    next_reclaim_at: Mapped[datetime | None]
    reclaimed_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(payload_text())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class WorkspaceTier(Base):
    """Durable hot/cold tiering state machine for persistent workspaces."""

    __tablename__ = "workspace_tiers"
    __table_args__ = (
        Index(
            "ix_workspace_tiers_idle",
            "environment_name",
            "tier_state",
            "last_active_at",
        ),
        Index(
            "ix_workspace_tiers_cool_req",
            "environment_name",
            "tier_state",
            "cool_requested_at",
        ),
        Index(
            "ix_workspace_tiers_cold_exp",
            "environment_name",
            "tier_state",
            "cold_expires_at",
        ),
        Index("ix_workspace_tiers_subject", "subject_kind", "subject_id"),
        CheckConstraint(
            "tier_state IN ('hot', 'cooling', 'cold', 'hydrating', 'cool_skipped', 'cold_purged')",
            name="tier_state",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    workspace_id: Mapped[str] = mapped_column(KeyText(128), primary_key=True)
    environment_name: Mapped[str] = mapped_column(KeyText(128))
    subject_kind: Mapped[str] = mapped_column(KeyText(64))
    subject_id: Mapped[str] = mapped_column(KeyText(128))
    storage_subpath: Mapped[str] = mapped_column(payload_text())
    tier_state: Mapped[str] = mapped_column(KeyText(32))
    generation: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    active_leases: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    lease_owner: Mapped[str | None] = mapped_column(KeyText(128))
    lease_expires_at: Mapped[datetime | None]
    archive_key: Mapped[str | None] = mapped_column(payload_text())
    manifest_key: Mapped[str | None] = mapped_column(payload_text())
    archive_sha256: Mapped[str | None] = mapped_column(KeyText(128))
    archive_bytes: Mapped[int | None] = mapped_column(BigInteger)
    total_bytes: Mapped[int | None] = mapped_column(BigInteger)
    file_count: Mapped[int | None]
    compression: Mapped[str | None] = mapped_column(KeyText(32))
    last_active_at: Mapped[datetime] = mapped_column(server_default=func.now())
    cooled_at: Mapped[datetime | None]
    cool_requested_at: Mapped[datetime | None]
    delete_requested_at: Mapped[datetime | None]
    cold_expires_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(payload_text())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
