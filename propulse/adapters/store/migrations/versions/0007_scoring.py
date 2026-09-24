"""Scoring: ``criteria_versions`` and ``offer_scores`` (story 2.4).

``criteria_versions`` holds one row per version of Bruno's stated criteria: ``id`` (UUIDv7),
``version`` (unique, from 1, monotonic), ``created_at`` and ``criteria`` (JSON text).

``offer_scores`` holds one row per scoring run: ``id`` (UUIDv7), ``run_key`` (unique),
``cache_key`` (the key of the inputs and configuration; a forced re-run of the same inputs
shares it), ``offer_id`` (references ``offers``), ``score``, ``rationale``, ``matched``,
``missed`` and ``required_languages`` (JSON lists), ``target_language``, ``prompt_version``,
``criteria_version``, ``cv_version`` and ``created_at``. An Offer's current Score is its latest
row. The whole database is encrypted, so the rationales are encrypted at rest.

Triggers make both tables append-only against data changes (DML): ``BEFORE UPDATE`` and
``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id (or version, or
run key), so ``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared with
the engine, which maps exactly these onto ``ScoringAppendOnlyViolation``.

``downgrade`` refuses while either table holds a row.

Revision ID: 0007
Revises: 0006
Create Date: 2026-09-24
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    CRITERIA_DELETE_REJECTED,
    CRITERIA_REPLACE_REJECTED,
    CRITERIA_UPDATE_REJECTED,
    SCORES_DELETE_REJECTED,
    SCORES_REPLACE_REJECTED,
    SCORES_UPDATE_REJECTED,
)

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CRITERIA_TABLE: Final = "criteria_versions"
SCORES_TABLE: Final = "offer_scores"
OFFER_INDEX: Final = "ix_offer_scores_offer_id"
CACHE_INDEX: Final = "ix_offer_scores_cache_key"
DOWNGRADE_REFUSED: Final = (
    "criteria_versions or offer_scores holds rows: refusing to drop them in a downgrade"
)
TRIGGERS: Final = {
    "criteria_versions_no_update": (
        "CREATE TRIGGER criteria_versions_no_update BEFORE UPDATE ON criteria_versions "
        f"BEGIN SELECT RAISE(ABORT, '{CRITERIA_UPDATE_REJECTED}'); END"
    ),
    "criteria_versions_no_delete": (
        "CREATE TRIGGER criteria_versions_no_delete BEFORE DELETE ON criteria_versions "
        f"BEGIN SELECT RAISE(ABORT, '{CRITERIA_DELETE_REJECTED}'); END"
    ),
    "criteria_versions_no_replace": (
        "CREATE TRIGGER criteria_versions_no_replace BEFORE INSERT ON criteria_versions "
        "WHEN EXISTS (SELECT 1 FROM criteria_versions WHERE id = NEW.id "
        "OR version = NEW.version) "
        f"BEGIN SELECT RAISE(ABORT, '{CRITERIA_REPLACE_REJECTED}'); END"
    ),
    "offer_scores_no_update": (
        "CREATE TRIGGER offer_scores_no_update BEFORE UPDATE ON offer_scores "
        f"BEGIN SELECT RAISE(ABORT, '{SCORES_UPDATE_REJECTED}'); END"
    ),
    "offer_scores_no_delete": (
        "CREATE TRIGGER offer_scores_no_delete BEFORE DELETE ON offer_scores "
        f"BEGIN SELECT RAISE(ABORT, '{SCORES_DELETE_REJECTED}'); END"
    ),
    "offer_scores_no_replace": (
        "CREATE TRIGGER offer_scores_no_replace BEFORE INSERT ON offer_scores "
        "WHEN EXISTS (SELECT 1 FROM offer_scores WHERE id = NEW.id OR run_key = NEW.run_key) "
        f"BEGIN SELECT RAISE(ABORT, '{SCORES_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create both tables, their indexes and their append-only triggers."""
    op.create_table(
        CRITERIA_TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, unique=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("criteria", sa.Text(), nullable=False),
        sa.CheckConstraint("version > 0", name="ck_criteria_versions_version"),
    )
    op.create_table(
        SCORES_TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("run_key", sa.Text(), nullable=False, unique=True),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("matched", sa.Text(), nullable=False),
        sa.Column("missed", sa.Text(), nullable=False),
        sa.Column("required_languages", sa.Text(), nullable=False),
        sa.Column("target_language", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("criteria_version", sa.Integer(), nullable=False),
        sa.Column("cv_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.CheckConstraint("score BETWEEN 0 AND 100", name="ck_offer_scores_score"),
        sa.CheckConstraint("target_language IN ('en', 'fr')", name="ck_offer_scores_language"),
    )
    op.create_index(OFFER_INDEX, SCORES_TABLE, ["offer_id"])
    op.create_index(CACHE_INDEX, SCORES_TABLE, ["cache_key"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop both tables; refuse while either holds a row.

    Raises:
        RuntimeError: A table holds at least one row; nothing was dropped.
    """
    bind = op.get_bind()
    for table in (CRITERIA_TABLE, SCORES_TABLE):
        stored = bind.execute(sa.select(sa.func.count()).select_from(sa.table(table)))
        if stored.scalar_one():
            raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(CACHE_INDEX, table_name=SCORES_TABLE)
    op.drop_index(OFFER_INDEX, table_name=SCORES_TABLE)
    op.drop_table(SCORES_TABLE)
    op.drop_table(CRITERIA_TABLE)
