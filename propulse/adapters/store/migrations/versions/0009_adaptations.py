"""Adaptations: ``adaptations`` (story 3.1).

``adaptations`` holds one row per CV adaptation run: ``id`` (UUIDv7), ``offer_id`` (references
``offers``), ``run_key`` (unique), ``cache_key`` (the key of the inputs and configuration; a
forced re-run of the same inputs shares it), ``cv_document`` (the adapted CV, JSON text),
``target_language``, ``cv_version``, ``prompt_version`` and ``created_at``. An Offer's current
adaptation is its latest row. The whole database is encrypted, so the adapted CVs are encrypted
at rest.

Triggers make the table append-only against data changes (DML): ``BEFORE UPDATE`` and
``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id or run key, so
``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared with the engine,
which maps exactly these onto ``AdaptationsAppendOnlyViolation``.

``downgrade`` refuses while the table holds a row.

Revision ID: 0009
Revises: 0008
Create Date: 2026-09-24
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    ADAPTATIONS_DELETE_REJECTED,
    ADAPTATIONS_REPLACE_REJECTED,
    ADAPTATIONS_UPDATE_REJECTED,
)

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "adaptations"
OFFER_INDEX: Final = "ix_adaptations_offer_id"
CACHE_INDEX: Final = "ix_adaptations_cache_key"
DOWNGRADE_REFUSED: Final = "adaptations holds rows: refusing to drop them in a downgrade"
TRIGGERS: Final = {
    "adaptations_no_update": (
        "CREATE TRIGGER adaptations_no_update BEFORE UPDATE ON adaptations "
        f"BEGIN SELECT RAISE(ABORT, '{ADAPTATIONS_UPDATE_REJECTED}'); END"
    ),
    "adaptations_no_delete": (
        "CREATE TRIGGER adaptations_no_delete BEFORE DELETE ON adaptations "
        f"BEGIN SELECT RAISE(ABORT, '{ADAPTATIONS_DELETE_REJECTED}'); END"
    ),
    "adaptations_no_replace": (
        "CREATE TRIGGER adaptations_no_replace BEFORE INSERT ON adaptations "
        "WHEN EXISTS (SELECT 1 FROM adaptations WHERE id = NEW.id OR run_key = NEW.run_key) "
        f"BEGIN SELECT RAISE(ABORT, '{ADAPTATIONS_REPLACE_REJECTED}'); END"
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
        sa.Column("target_language", sa.Text(), nullable=False),
        sa.Column("cv_version", sa.Integer(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.CheckConstraint("target_language IN ('en', 'fr')", name="ck_adaptations_language"),
        sa.CheckConstraint("cv_version > 0", name="ck_adaptations_cv_version"),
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
