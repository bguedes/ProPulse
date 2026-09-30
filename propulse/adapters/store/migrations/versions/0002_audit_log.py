"""The append-only ``audit_log`` table (story 1.5, AD-18).

One column per envelope field, plus ``payload`` and ``detail`` as JSON text, and
``inserted_at``, which SQLite itself sets when the row is written; the ORM never sets it.
A ``CHECK`` holds ``timestamp`` to the ``YYYY-MM-DDTHH:MM:SS.sssZ`` shape.

Triggers make the table append-only against data changes (DML), whichever session or
statement issues them:

- ``BEFORE UPDATE`` always aborts;
- ``BEFORE DELETE`` aborts unless the row was inserted more than 90 days ago, the window
  story 1.6's retention compacts. It is gated on ``inserted_at``, not on the caller-supplied
  ``timestamp``, so a backdated entry is not deletable early;
- ``BEFORE INSERT`` aborts when the id already exists, so ``INSERT OR REPLACE`` cannot
  overwrite a row behind the delete trigger's back.

SQLite triggers cannot stop schema changes (``DROP``, ``ALTER``, ``DROP TRIGGER``). Those are
kept out of the code by a confinement test instead: SQL text naming ``audit_log`` together
with such DDL may appear only in this migrations directory
(``tests/unit/test_store_confinement.py``).

The abort messages are shared with the engine, which maps exactly these onto
``AuditAppendOnlyViolation`` (see ``propulse.adapters.store.append_only``).

Timestamps are fixed-width ``YYYY-MM-DDTHH:MM:SS.mmmZ`` text, the format SQLite's
``strftime('%Y-%m-%dT%H:%M:%fZ', ...)`` also produces, so text comparison orders them.

Revision ID: 0002
Revises: 0001
Create Date: 2026-09-23
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    RECENT_DELETE_REJECTED,
    REPLACE_REJECTED,
    RETENTION_CUTOFF_SQL,
    UPDATE_REJECTED,
)

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "audit_log"
NOW_SQL: Final = "(strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
TIMESTAMP_SHAPE_SQL: Final = (
    "timestamp GLOB "
    "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9]Z'"
)
INDEXED: Final = ("timestamp", "component", "offer_id")
DOWNGRADE_REFUSED: Final = "audit_log holds audit entries: refusing to drop it in a downgrade"
TRIGGERS: Final = {
    "audit_log_no_update": (
        "CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log "
        f"BEGIN SELECT RAISE(ABORT, '{UPDATE_REJECTED}'); END"
    ),
    "audit_log_no_recent_delete": (
        "CREATE TRIGGER audit_log_no_recent_delete BEFORE DELETE ON audit_log "
        f"WHEN OLD.inserted_at >= {RETENTION_CUTOFF_SQL} "
        f"BEGIN SELECT RAISE(ABORT, '{RECENT_DELETE_REJECTED}'); END"
    ),
    "audit_log_no_replace": (
        "CREATE TRIGGER audit_log_no_replace BEFORE INSERT ON audit_log "
        "WHEN EXISTS (SELECT 1 FROM audit_log WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create ``audit_log``, its indexes and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("timestamp", sa.Text(), nullable=False),
        sa.Column("component", sa.Text(), nullable=False),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("offer_id", sa.Text(), nullable=True),
        sa.Column("run_key", sa.Text(), nullable=True),
        sa.Column("input_hash", sa.Text(), nullable=True),
        sa.Column("output_hash", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("cost_micro_eur", sa.Integer(), nullable=True),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("inserted_at", sa.Text(), nullable=False, server_default=sa.text(NOW_SQL)),
        sa.CheckConstraint(TIMESTAMP_SHAPE_SQL, name="ck_audit_log_timestamp_shape"),
    )
    for column in INDEXED:
        op.create_index(f"ix_{TABLE}_{column}", TABLE, [column])
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the triggers, the indexes and the table; refuse while any audit row exists.

    Raises:
        RuntimeError: ``audit_log`` holds at least one row; nothing was dropped.
    """
    logged = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if logged.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    for column in INDEXED:
        op.drop_index(f"ix_{TABLE}_{column}", table_name=TABLE)
    op.drop_table(TABLE)
