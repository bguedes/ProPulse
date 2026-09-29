"""Keyword flags and language rejections (story 3.6).

``adaptations.missing_keywords`` is ``TEXT NOT NULL DEFAULT '[]'``: a JSON list of the Offer's
matched keywords absent from the stored CV's opening sections, on an adaptation stored flagged
because no attempt passed every gate. Every adaptation stored
before this revision reads back as ``[]``: none was keyword-checked, and none is flagged.

``adaptation_rejections.detected_language`` is ``TEXT NULL`` with a ``CHECK`` (``NULL``, ``en``
or ``fr``; SQLite accepts a column constraint in ``ADD COLUMN``): ``en`` or ``fr`` when the
rejected attempt was written in a language other than the Offer's ``target_language``; ``NULL``
for a claims-only rejection, every rejection stored before this revision included.

Adding a column leaves the append-only triggers of ``0009`` and ``0016`` in place: they name no
column, and ``ALTER TABLE ... ADD COLUMN`` is not a data change they guard.

``downgrade`` drops both columns only while no adaptation holds a keyword flag and no rejection
names a language; otherwise it refuses, so no flag and no language rejection is lost.

Revision ID: 0018
Revises: 0017
Create Date: 2026-09-29
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADAPTATIONS: Final = "adaptations"
KEYWORDS: Final = "missing_keywords"
REJECTIONS: Final = "adaptation_rejections"
LANGUAGE: Final = "detected_language"
EMPTY: Final = "[]"
DOWNGRADE_REFUSED: Final = (
    "adaptations holds keyword flags or adaptation_rejections names a detected language: "
    "refusing to drop them in a downgrade"
)


def upgrade() -> None:
    """Add ``missing_keywords`` (``'[]'`` for every adaptation) and ``detected_language``."""
    op.add_column(
        ADAPTATIONS,
        sa.Column(KEYWORDS, sa.Text(), nullable=False, server_default=sa.text(f"'{EMPTY}'")),
    )
    op.execute(
        f"ALTER TABLE {REJECTIONS} ADD COLUMN {LANGUAGE} TEXT "
        f"CHECK ({LANGUAGE} IS NULL OR {LANGUAGE} IN ('en', 'fr'))"
    )


def downgrade() -> None:
    """Drop both columns; refuse while any row holds a value either would lose.

    Raises:
        RuntimeError: An adaptation is keyword-flagged or a rejection names a language;
            nothing was dropped.
    """
    bind = op.get_bind()
    flagged = bind.execute(
        sa.select(sa.func.count())
        .select_from(sa.table(ADAPTATIONS, sa.column(KEYWORDS)))
        .where(sa.column(KEYWORDS) != EMPTY)
    ).scalar_one()
    named = bind.execute(
        sa.select(sa.func.count())
        .select_from(sa.table(REJECTIONS, sa.column(LANGUAGE)))
        .where(sa.column(LANGUAGE).is_not(None))
    ).scalar_one()
    if flagged or named:
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(REJECTIONS, LANGUAGE)
    op.drop_column(ADAPTATIONS, KEYWORDS)
