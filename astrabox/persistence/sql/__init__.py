"""AstraBox's PostgreSQL store.

* :mod:`.engine`: the shared engine and pool diagnostics.
* :mod:`.base`: the declarative base, naming conventions and time conversions.
* :mod:`.ops`: statement execution with cancellation shielding and constraint errors.
* :mod:`.migrate`: schema upgrades at server start.
* :mod:`.models`: every table, one module per domain.
"""

from __future__ import annotations

from astrabox.persistence.errors import ForeignKeyViolation, UniqueViolation
from astrabox.persistence.sql.base import Base, from_iso, to_iso
from astrabox.persistence.sql.ops import (
    autocommit,
    execute,
    fetch_all,
    fetch_one,
    fetch_value,
    returning_one,
    transaction,
)

from astrabox.persistence.sql import statements as _statements  # noqa: F401 - registers dialect compilers

__all__ = [
    "Base",
    "ForeignKeyViolation",
    "UniqueViolation",
    "autocommit",
    "execute",
    "fetch_all",
    "fetch_one",
    "fetch_value",
    "from_iso",
    "returning_one",
    "to_iso",
    "transaction",
]
