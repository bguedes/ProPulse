"""Careers health: what each read says about an employer's careers source (story 8.5).

``careers_health``: one row per index or detail read that says something about its source:
``id`` (UUIDv7), ``employer`` (the registry entry's name), ``source`` (``sitemap``, ``board``,
``cxs`` or ``detail``), ``status`` (``ok`` or ``degraded``), ``cause`` (the named cause of a
``degraded`` row, ``NULL`` for ``ok``), ``run_key`` (the careers run or resolution attempt the
read belongs to) and ``observed_at``. A source's current health is its latest row.

Triggers make the table append-only against data changes (DML), like ``0025``: ``BEFORE
UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id, so
``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared with the engine,
which maps exactly these onto ``CareersHealthAppendOnlyViolation``.

``downgrade`` refuses while the table holds a row.

Revision ID: 0026
Revises: 0025
Create Date: 2026-10-03
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    CAREERS_HEALTH_DELETE_REJECTED,
    CAREERS_HEALTH_REPLACE_REJECTED,
    CAREERS_HEALTH_UPDATE_REJECTED,
)

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "careers_health"
SOURCE_INDEX: Final = "ix_careers_health_employer_source_id"
DOWNGRADE_REFUSED: Final = "careers_health holds rows: refusing to drop it in a downgrade"
SOURCES: Final = ("sitemap", "board", "cxs", "detail")
STATUSES: Final = ("ok", "degraded")

TRIGGERS: Final = {
    f"{TABLE}_no_update": (
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{CAREERS_HEALTH_UPDATE_REJECTED}'); END"
    ),
    f"{TABLE}_no_delete": (
        f"CREATE TRIGGER {TABLE}_no_delete BEFORE DELETE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{CAREERS_HEALTH_DELETE_REJECTED}'); END"
    ),
    f"{TABLE}_no_replace": (
        f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
        f"WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{CAREERS_HEALTH_REPLACE_REJECTED}'); END"
    ),
}


def _among(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("employer", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("cause", sa.Text(), nullable=True),
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.Text(), nullable=False),
        sa.CheckConstraint(f"source IN ({_among(SOURCES)})", name="ck_careers_health_source"),
        sa.CheckConstraint(f"status IN ({_among(STATUSES)})", name="ck_careers_health_status"),
        sa.CheckConstraint(
            "(status = 'ok' AND cause IS NULL) OR (status = 'degraded' AND cause IS NOT NULL)",
            name="ck_careers_health_cause",
        ),
    )
    op.create_index(SOURCE_INDEX, TABLE, ["employer", "source", "id"])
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
    op.drop_index(SOURCE_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
