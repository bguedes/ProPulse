"""The Ensemble joins generation: an adaptation's source, and the fallbacks (story 4.3b).

``adaptations`` gains three columns:

- ``source``: ``TEXT NOT NULL DEFAULT 'baseline'`` with a ``CHECK`` (``baseline`` or
  ``ensemble``). Every adaptation stored before this revision is the baseline's.
- ``ensemble_run_id``: ``TEXT NULL``, the ``ensemble_runs`` id an adopted winner came from. It
  carries no ``REFERENCES`` clause, since SQLite cannot drop a column a foreign key names, so a
  downgrade could not remove it; the domain sets it exactly when the source is ``ensemble``.
- ``ensemble_winner``: ``TEXT NULL`` with a ``CHECK`` (``NULL``, ``ats``, ``recruiter`` or
  ``balanced``), the winning adapter. Its ``CHECK`` also holds the three columns together:
  ``(source = 'ensemble') = (ensemble_run_id IS NOT NULL AND ensemble_winner IS NOT NULL)``
  (SQLite lets a column constraint name the other columns). A downgrade drops it first, which
  frees the two columns it names.

Adding a column leaves the append-only triggers of ``0009`` in place: they name no column, and
``ALTER TABLE ... ADD COLUMN`` is not a data change they guard.

``ensemble_fallbacks``: one row each time generation kept the baseline adaptation because the
Ensemble gave no CV: ``id`` (UUIDv7), ``offer_id`` (references ``offers``),
``adaptation_run_key`` (the adaptation kept, indexed with ``id``: the Brief reads the
latest by it, by highest id, UUIDv7),
``ensemble_run_id`` (the run that gave no winner, ``NULL`` when the Ensemble raised before
storing one), ``reason`` (one line, at most 700 characters: statuses, adapters, gates and error
types only) and ``created_at``. Triggers make it append-only against data changes, like
``0027``: ``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on
an existing id. The abort messages are shared with the engine, which maps them onto
``EnsembleRunsAppendOnlyViolation``.

``downgrade`` refuses while an adaptation is an Ensemble winner or a fallback is stored.

Revision ID: 0028
Revises: 0027
Create Date: 2026-10-03
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    ADAPTATION_SOURCE_CHECK,
    ADAPTATION_WINNER_CHECK,
    ENSEMBLE_FALLBACK_REASON_CHECK,
    ENSEMBLE_FALLBACKS_DELETE_REJECTED,
    ENSEMBLE_FALLBACKS_REPLACE_REJECTED,
    ENSEMBLE_FALLBACKS_UPDATE_REJECTED,
)

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADAPTATIONS: Final = "adaptations"
FALLBACKS: Final = "ensemble_fallbacks"
FALLBACK_INDEX: Final = "ix_ensemble_fallbacks_adaptation_run_key"
DOWNGRADE_REFUSED: Final = (
    "adaptations holds an Ensemble winner or ensemble_fallbacks holds rows: "
    "refusing to drop them in a downgrade"
)
SOURCE_CHECK: Final = ADAPTATION_SOURCE_CHECK
WINNER_CHECK: Final = ADAPTATION_WINNER_CHECK
REASON_CHECK: Final = ENSEMBLE_FALLBACK_REASON_CHECK
TRIGGERS: Final = {
    f"{FALLBACKS}_no_update": (
        f"CREATE TRIGGER {FALLBACKS}_no_update BEFORE UPDATE ON {FALLBACKS} "
        f"BEGIN SELECT RAISE(ABORT, '{ENSEMBLE_FALLBACKS_UPDATE_REJECTED}'); END"
    ),
    f"{FALLBACKS}_no_delete": (
        f"CREATE TRIGGER {FALLBACKS}_no_delete BEFORE DELETE ON {FALLBACKS} "
        f"BEGIN SELECT RAISE(ABORT, '{ENSEMBLE_FALLBACKS_DELETE_REJECTED}'); END"
    ),
    f"{FALLBACKS}_no_replace": (
        f"CREATE TRIGGER {FALLBACKS}_no_replace BEFORE INSERT ON {FALLBACKS} "
        f"WHEN EXISTS (SELECT 1 FROM {FALLBACKS} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{ENSEMBLE_FALLBACKS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Add the three ``adaptations`` columns; create ``ensemble_fallbacks`` and its triggers."""
    op.execute(
        f"ALTER TABLE {ADAPTATIONS} ADD COLUMN source TEXT NOT NULL DEFAULT 'baseline' "
        f"CHECK ({SOURCE_CHECK})"
    )
    op.execute(f"ALTER TABLE {ADAPTATIONS} ADD COLUMN ensemble_run_id TEXT")
    op.execute(f"ALTER TABLE {ADAPTATIONS} ADD COLUMN ensemble_winner TEXT CHECK ({WINNER_CHECK})")
    op.create_table(
        FALLBACKS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("adaptation_run_key", sa.Text(), nullable=False),
        sa.Column("ensemble_run_id", sa.Text(), sa.ForeignKey("ensemble_runs.id"), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.CheckConstraint(REASON_CHECK, name="ck_ensemble_fallbacks_reason"),
    )
    op.create_index(FALLBACK_INDEX, FALLBACKS, ["adaptation_run_key", "id"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def _count(statement: sa.Select[tuple[int]]) -> int:
    return int(op.get_bind().execute(statement).scalar_one())


def downgrade() -> None:
    """Drop the table and the three columns; refuse while either holds what it would lose.

    Raises:
        RuntimeError: An adaptation is an Ensemble winner or a fallback is stored; nothing was
            dropped.
    """
    adopted = _count(
        sa.select(sa.func.count())
        .select_from(sa.table(ADAPTATIONS, sa.column("source")))
        .where(sa.column("source") != "baseline")
    )
    fallbacks = _count(sa.select(sa.func.count()).select_from(sa.table(FALLBACKS)))
    if adopted or fallbacks:
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(FALLBACK_INDEX, table_name=FALLBACKS)
    op.drop_table(FALLBACKS)
    for column in ("ensemble_winner", "ensemble_run_id", "source"):
        op.drop_column(ADAPTATIONS, column)
