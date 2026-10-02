"""Posting reads: a candidate's posting, read from the employer's page (story 8.4a, ADR-0010).

``posting_reads``: one row per read of a resolution candidate's posting: ``id`` (UUIDv7),
``offer_id`` (references ``offers``), ``run_key`` (the resolution attempt's run key),
``rank`` (the candidate's rank in that attempt, 1 to 3), ``url`` (the candidate's URL),
``status`` (``ok``, ``unreachable``, ``unparseable`` or ``empty_description``), ``cause`` (the
fetch status or the named cause, or ``NULL``), ``description`` (the plain text, at most
100 000 characters, ``NULL`` unless ``ok``), ``apply_url`` (``NULL`` unless ``ok``),
``description_length`` and ``read_at``.

The Offer is never touched: ``offers.hydration`` keeps its values, and "fetched" is derived
from an ``ok`` read of the latest attempt's top candidate (story 8.4b).

Triggers make the table append-only against data changes (DML), like ``0023``: ``BEFORE
UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id, so
``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared with the engine,
which maps exactly these onto ``PostingReadsAppendOnlyViolation``.

``downgrade`` refuses while the table holds a row.

Revision ID: 0024
Revises: 0023
Create Date: 2026-10-02
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    POSTING_READS_DELETE_REJECTED,
    POSTING_READS_REPLACE_REJECTED,
    POSTING_READS_UPDATE_REJECTED,
)

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "posting_reads"
OFFER_INDEX: Final = "ix_posting_reads_offer_id"
DOWNGRADE_REFUSED: Final = "posting_reads holds rows: refusing to drop it in a downgrade"
STATUSES: Final = ("ok", "unreachable", "unparseable", "empty_description")
MAX_RANK: Final = 3
MAX_DESCRIPTION_LENGTH: Final = 100_000

TRIGGERS: Final = {
    f"{TABLE}_no_update": (
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{POSTING_READS_UPDATE_REJECTED}'); END"
    ),
    f"{TABLE}_no_delete": (
        f"CREATE TRIGGER {TABLE}_no_delete BEFORE DELETE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{POSTING_READS_DELETE_REJECTED}'); END"
    ),
    f"{TABLE}_no_replace": (
        f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
        f"WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{POSTING_READS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    allowed = ", ".join(f"'{status}'" for status in STATUSES)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("cause", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("apply_url", sa.Text(), nullable=True),
        sa.Column("description_length", sa.Integer(), nullable=False),
        sa.Column("read_at", sa.Text(), nullable=False),
        sa.CheckConstraint(f"status IN ({allowed})", name="ck_posting_reads_status"),
        sa.CheckConstraint(f"rank BETWEEN 1 AND {MAX_RANK}", name="ck_posting_reads_rank"),
        sa.CheckConstraint(
            f"description_length BETWEEN 0 AND {MAX_DESCRIPTION_LENGTH}",
            name="ck_posting_reads_description_length",
        ),
        sa.CheckConstraint(
            "(status = 'ok') = (description IS NOT NULL AND apply_url IS NOT NULL)",
            name="ck_posting_reads_ok_has_text",
        ),
    )
    op.create_index(OFFER_INDEX, TABLE, ["offer_id"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the table; refuse while it holds a row.

    Raises:
        RuntimeError: The table holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if int(stored.scalar_one()):
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(OFFER_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
