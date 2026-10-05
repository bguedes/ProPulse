"""Generation jobs carry a scope, drafts what they drafted, edits their budget (story 9.2).

``scope`` is ``TEXT NOT NULL DEFAULT 'full'`` with a ``CHECK`` holding it to ``full`` (the CV
adaptation, then the answers) or ``answers`` (the answers stage only, against the stored
adaptation). Every stored job starts as ``full``, which is what it ran. The partial unique index
of ``0019`` is unchanged: one job in flight per Offer, whatever its scope.

``answer_drafts.drafted_fields`` (``TEXT NULL``, a JSON list of labels) names the answers an
answers-only run drafted, the others having been kept; ``NULL`` when the run drafted them all.
``answer_edits.char_budget`` (``INTEGER NULL``, positive) is the question's budget when Bruno
wrote the edit, so a budget changed after it flags the edit; ``NULL`` for older edits.

``downgrade`` drops the columns only while no job is scoped ``answers``; otherwise it refuses,
so no stored job changes what it says it ran.

Revision ID: 0036
Revises: 0035
Create Date: 2026-10-05
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "generation_jobs"
COLUMN: Final = "scope"
DRAFTS: Final = "answer_drafts"
DRAFTED: Final = "drafted_fields"
EDITS: Final = "answer_edits"
BUDGET: Final = "char_budget"
DOWNGRADE_REFUSED: Final = (
    "generation_jobs holds answers-only jobs: refusing to drop their scope in a downgrade"
)


def upgrade() -> None:
    """Add ``scope`` (``full`` for every stored job), ``drafted_fields`` and ``char_budget``."""
    # A column CHECK, which SQLite accepts in ADD COLUMN; op.add_column would not render it.
    op.execute(
        f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} TEXT NOT NULL DEFAULT 'full' "
        f"CONSTRAINT ck_generation_jobs_scope CHECK ({COLUMN} IN ('full', 'answers'))"
    )
    op.add_column(DRAFTS, sa.Column(DRAFTED, sa.Text(), nullable=True))
    op.execute(
        f"ALTER TABLE {EDITS} ADD COLUMN {BUDGET} INTEGER "
        f"CONSTRAINT ck_answer_edits_char_budget CHECK ({BUDGET} IS NULL OR {BUDGET} > 0)"
    )


def downgrade() -> None:
    """Drop the three columns; refuse while any job is scoped ``answers``.

    Raises:
        RuntimeError: At least one job is answers-only; nothing was dropped.
    """
    held = op.get_bind().execute(
        sa.select(sa.func.count())
        .select_from(sa.table(TABLE, sa.column(COLUMN)))
        .where(sa.column(COLUMN) != "full")
    )
    if held.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(EDITS, BUDGET)
    op.drop_column(DRAFTS, DRAFTED)
    op.drop_column(TABLE, COLUMN)
