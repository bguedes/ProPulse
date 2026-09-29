"""Adaptation rejections: ``adaptation_rejections`` (story 3.4).

``adaptation_rejections`` holds one row per adaptation run whose every attempt failed the claim
gate: ``id`` (UUIDv7), ``offer_id`` (references ``offers``), ``run_key`` (unique),
``cache_key``, ``cv_document`` (the last attempt's CV, ungated, JSON text), ``findings`` and
``drops`` (JSON lists), ``target_language``, ``cv_version``, ``prompt_version`` and
``created_at``. A rejection is never exported: the export reads only ``adaptations``. The whole
database is encrypted, so the ungated CVs are encrypted at rest.

Triggers make the table append-only, like ``adaptations`` (migration ``0009``): ``BEFORE
UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id or
run key. The engine maps their messages onto ``AdaptationsAppendOnlyViolation``.

``downgrade`` refuses while the table holds a row.

Revision ID: 0016
Revises: 0015
Create Date: 2026-09-29
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    REJECTIONS_DELETE_REJECTED,
    REJECTIONS_REPLACE_REJECTED,
    REJECTIONS_UPDATE_REJECTED,
)

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "adaptation_rejections"
OFFER_INDEX: Final = "ix_adaptation_rejections_offer_id"
CACHE_INDEX: Final = "ix_adaptation_rejections_cache_key"
DOWNGRADE_REFUSED: Final = "adaptation_rejections holds rows: refusing to drop them in a downgrade"
TRIGGERS: Final = {
    "adaptation_rejections_no_update": (
        "CREATE TRIGGER adaptation_rejections_no_update BEFORE UPDATE ON adaptation_rejections "
        f"BEGIN SELECT RAISE(ABORT, '{REJECTIONS_UPDATE_REJECTED}'); END"
    ),
    "adaptation_rejections_no_delete": (
        "CREATE TRIGGER adaptation_rejections_no_delete BEFORE DELETE ON adaptation_rejections "
        f"BEGIN SELECT RAISE(ABORT, '{REJECTIONS_DELETE_REJECTED}'); END"
    ),
    "adaptation_rejections_no_replace": (
        "CREATE TRIGGER adaptation_rejections_no_replace BEFORE INSERT ON adaptation_rejections "
        "WHEN EXISTS (SELECT 1 FROM adaptation_rejections "
        "WHERE id = NEW.id OR run_key = NEW.run_key) "
        f"BEGIN SELECT RAISE(ABORT, '{REJECTIONS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create the table, its indexes and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False, unique=True),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("cv_document", sa.Text(), nullable=False),
        sa.Column("findings", sa.Text(), nullable=False),
        sa.Column("drops", sa.Text(), nullable=False),
        sa.Column("target_language", sa.Text(), nullable=False),
        sa.Column("cv_version", sa.Integer(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "target_language IN ('en', 'fr')", name="ck_adaptation_rejections_language"
        ),
        sa.CheckConstraint("cv_version > 0", name="ck_adaptation_rejections_cv_version"),
    )
    op.create_index(OFFER_INDEX, TABLE, ["offer_id"])
    op.create_index(CACHE_INDEX, TABLE, ["cache_key"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the table; refuse while it holds a row.

    Raises:
        RuntimeError: The table holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if stored.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(CACHE_INDEX, table_name=TABLE)
    op.drop_index(OFFER_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
