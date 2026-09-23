"""The append-only ``audit_archive`` table (story 1.6, FR-9b).

Retention moves ``audit_log`` rows older than 90 days into one archive row per boot: a
zlib-compressed JSONL ``blob`` of the full rows, in ``timestamp, id`` order, with the count,
the first and last timestamps, the first and last ``inserted_at`` and the cutoff SQLite
computed beside it. ``audit_log`` gains an index on ``inserted_at``, which retention filters
on. The encrypted database holds both tables, so the
archive is encrypted at rest like everything else. Nothing reads or unpacks an archive until
the Epic 5 viewer.

Triggers make the table append-only against data changes (DML):

- ``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort;
- ``BEFORE INSERT`` aborts when the id already exists, so ``INSERT OR REPLACE`` cannot
  overwrite an archive behind the delete trigger's back, as for ``audit_log``.

``downgrade`` refuses while ``audit_archive`` holds a row: dropping it would destroy the only
copy of the archived entries.

The abort messages are shared with the engine, which maps exactly these onto
``AuditAppendOnlyViolation`` (see ``propulse.adapters.store.append_only``).

Revision ID: 0003
Revises: 0002
Create Date: 2026-09-23
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    ARCHIVE_DELETE_REJECTED,
    ARCHIVE_REPLACE_REJECTED,
    ARCHIVE_UPDATE_REJECTED,
)

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "audit_archive"
LOG_TABLE: Final = "audit_log"
INSERTED_AT_INDEX: Final = "ix_audit_log_inserted_at"
DOWNGRADE_REFUSED: Final = (
    "audit_archive holds archived audit entries: refusing to drop it in a downgrade"
)
TRIGGERS: Final = {
    "audit_archive_no_update": (
        "CREATE TRIGGER audit_archive_no_update BEFORE UPDATE ON audit_archive "
        f"BEGIN SELECT RAISE(ABORT, '{ARCHIVE_UPDATE_REJECTED}'); END"
    ),
    "audit_archive_no_delete": (
        "CREATE TRIGGER audit_archive_no_delete BEFORE DELETE ON audit_archive "
        f"BEGIN SELECT RAISE(ABORT, '{ARCHIVE_DELETE_REJECTED}'); END"
    ),
    "audit_archive_no_replace": (
        "CREATE TRIGGER audit_archive_no_replace BEFORE INSERT ON audit_archive "
        "WHEN EXISTS (SELECT 1 FROM audit_archive WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{ARCHIVE_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create ``audit_archive`` and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("archived_at", sa.Text(), nullable=False),
        sa.Column("first_timestamp", sa.Text(), nullable=False),
        sa.Column("last_timestamp", sa.Text(), nullable=False),
        sa.Column("first_inserted_at", sa.Text(), nullable=False),
        sa.Column("last_inserted_at", sa.Text(), nullable=False),
        sa.Column("cutoff", sa.Text(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("codec", sa.Text(), nullable=False),
        sa.Column("blob", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint("row_count > 0", name="ck_audit_archive_row_count"),
    )
    for statement in TRIGGERS.values():
        op.execute(statement)
    op.create_index(INSERTED_AT_INDEX, LOG_TABLE, ["inserted_at"])


def downgrade() -> None:
    """Drop the index, the triggers and the table; refuse while any archive row exists.

    Raises:
        RuntimeError: ``audit_archive`` holds at least one row; nothing was dropped.
    """
    archived = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if archived.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_index(INSERTED_AT_INDEX, table_name=LOG_TABLE)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_table(TABLE)
