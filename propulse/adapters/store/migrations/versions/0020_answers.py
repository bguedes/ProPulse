"""Drafted answers and Bruno's edits: ``answer_drafts`` and ``answer_edits`` (story 3.8).

``answer_drafts`` holds one row per drafting run: ``id`` (UUIDv7), ``offer_id`` (references
``offers``), ``run_key`` (unique), ``cache_key`` (the key of the inputs and configuration; a
forced re-run of the same inputs shares it), ``target_language``, ``prompt_version``, ``answers``
(a JSON list: per answer its field, text, budget and flags) and ``created_at``. An Offer's
current draft is its latest row. Triggers make it append-only against data changes (DML):
``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing
id or run key, so ``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared
with the engine, which maps exactly these onto ``AnswerDraftsAppendOnlyViolation``.

``answer_edits`` holds Bruno's edits: ``id`` (UUIDv7), ``application_id`` (references
``applications``), ``field`` (the open question's label), ``text`` (1 to 20 000 characters)
and ``updated_at``; a unique index on ``(application_id, field)`` keeps one current edit per
field.

``downgrade`` refuses while either table holds a row.

Revision ID: 0020
Revises: 0019
Create Date: 2026-09-30
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    ANSWER_DRAFTS_DELETE_REJECTED,
    ANSWER_DRAFTS_REPLACE_REJECTED,
    ANSWER_DRAFTS_UPDATE_REJECTED,
)

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DRAFTS: Final = "answer_drafts"
EDITS: Final = "answer_edits"
DRAFTS_OFFER_INDEX: Final = "ix_answer_drafts_offer_id"
DRAFTS_CACHE_INDEX: Final = "ix_answer_drafts_cache_key"
EDITS_FIELD_INDEX: Final = "ux_answer_edits_field"
DOWNGRADE_REFUSED: Final = "{table} holds rows: refusing to drop them in a downgrade"
TRIGGERS: Final = {
    "answer_drafts_no_update": (
        "CREATE TRIGGER answer_drafts_no_update BEFORE UPDATE ON answer_drafts "
        f"BEGIN SELECT RAISE(ABORT, '{ANSWER_DRAFTS_UPDATE_REJECTED}'); END"
    ),
    "answer_drafts_no_delete": (
        "CREATE TRIGGER answer_drafts_no_delete BEFORE DELETE ON answer_drafts "
        f"BEGIN SELECT RAISE(ABORT, '{ANSWER_DRAFTS_DELETE_REJECTED}'); END"
    ),
    "answer_drafts_no_replace": (
        "CREATE TRIGGER answer_drafts_no_replace BEFORE INSERT ON answer_drafts "
        "WHEN EXISTS (SELECT 1 FROM answer_drafts WHERE id = NEW.id OR run_key = NEW.run_key) "
        f"BEGIN SELECT RAISE(ABORT, '{ANSWER_DRAFTS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create both tables, their indexes and the drafts' append-only triggers."""
    op.create_table(
        DRAFTS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False, unique=True),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("target_language", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("answers", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.CheckConstraint("target_language IN ('en', 'fr')", name="ck_answer_drafts_language"),
    )
    op.create_index(DRAFTS_OFFER_INDEX, DRAFTS, ["offer_id"])
    op.create_index(DRAFTS_CACHE_INDEX, DRAFTS, ["cache_key"])
    op.create_table(
        EDITS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("application_id", sa.Text(), sa.ForeignKey("applications.id"), nullable=False),
        sa.Column("field", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.CheckConstraint("length(field) > 0", name="ck_answer_edits_field"),
        sa.CheckConstraint("length(text) BETWEEN 1 AND 20000", name="ck_answer_edits_text"),
    )
    op.create_index(EDITS_FIELD_INDEX, EDITS, ["application_id", "field"], unique=True)
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop both tables; refuse while either holds a row.

    Raises:
        RuntimeError: A table holds at least one row; nothing was dropped.
    """
    for table in (DRAFTS, EDITS):
        stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(table)))
        if stored.scalar_one():
            raise RuntimeError(DOWNGRADE_REFUSED.format(table=table))
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(EDITS_FIELD_INDEX, table_name=EDITS)
    op.drop_table(EDITS)
    op.drop_index(DRAFTS_CACHE_INDEX, table_name=DRAFTS)
    op.drop_index(DRAFTS_OFFER_INDEX, table_name=DRAFTS)
    op.drop_table(DRAFTS)
