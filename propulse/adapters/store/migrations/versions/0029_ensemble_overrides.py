"""Bruno overrules the Judge: the overrides, and the adaptation that adopts one (story 4.5).

``ensemble_overrides``: one row each time Bruno chose a kept candidate of a run: ``id``
(UUIDv7), ``application_id`` (references ``applications``, indexed: the choice is human-authored
state against the Application, outside the stage artifacts, AD-23), ``offer_id`` (references
``offers``), ``ensemble_run_id`` (references ``ensemble_runs``; indexed with ``id``: a run's
latest override is its highest id, UUIDv7), ``from_adapter`` (the Judge's winner, ``NULL`` when
the Judge gave no decision), ``to_adapter`` (the adapter chosen), ``adaptation_run_key`` (the
adaptation adopting the choice, appended in the same unit of work) and ``chosen_at``. Both
adapters are checked against the three adapters. Triggers make it append-only against data
changes, like ``0028``: ``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE
INSERT`` aborts on an existing id, and on an Offer that is not the run's or the Application's.
The abort messages are shared with the engine, which maps them onto
``EnsembleRunsAppendOnlyViolation``.

``adaptations`` gains two flags, each ``INTEGER NOT NULL DEFAULT 0`` with a ``CHECK``:
``ensemble_overridden`` (``1`` only on an Ensemble source: a candidate chosen over the Judge's
winner) and ``ensemble_unjudged`` (``1`` only on an Ensemble source not overridden: a candidate
chosen on a run whose Judge gave no decision). Adding a column leaves the append-only triggers
of ``0009`` in place. A downgrade drops them first, ``ensemble_unjudged`` before the column its
check names, which frees ``source`` for ``0028``'s downgrade.

``downgrade`` refuses while an override is stored or an adaptation carries either flag.

Revision ID: 0029
Revises: 0028
Create Date: 2026-10-03
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    ADAPTATION_OVERRIDDEN_CHECK,
    ADAPTATION_UNJUDGED_CHECK,
    ENSEMBLE_OVERRIDES_DELETE_REJECTED,
    ENSEMBLE_OVERRIDES_OFFER_REJECTED,
    ENSEMBLE_OVERRIDES_REPLACE_REJECTED,
    ENSEMBLE_OVERRIDES_UPDATE_REJECTED,
)

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADAPTATIONS: Final = "adaptations"
OVERRIDES: Final = "ensemble_overrides"
RUN_INDEX: Final = "ix_ensemble_overrides_run_id"
APPLICATION_INDEX: Final = "ix_ensemble_overrides_application_id"
OVERRIDDEN: Final = "ensemble_overridden"
UNJUDGED: Final = "ensemble_unjudged"
DOWNGRADE_REFUSED: Final = (
    "ensemble_overrides holds rows or an adaptation is marked chosen: "
    "refusing to drop them in a downgrade"
)
ADAPTERS: Final = "('ats', 'recruiter', 'balanced')"
TRIGGERS: Final = {
    f"{OVERRIDES}_no_update": (
        f"CREATE TRIGGER {OVERRIDES}_no_update BEFORE UPDATE ON {OVERRIDES} "
        f"BEGIN SELECT RAISE(ABORT, '{ENSEMBLE_OVERRIDES_UPDATE_REJECTED}'); END"
    ),
    f"{OVERRIDES}_no_delete": (
        f"CREATE TRIGGER {OVERRIDES}_no_delete BEFORE DELETE ON {OVERRIDES} "
        f"BEGIN SELECT RAISE(ABORT, '{ENSEMBLE_OVERRIDES_DELETE_REJECTED}'); END"
    ),
    f"{OVERRIDES}_no_replace": (
        f"CREATE TRIGGER {OVERRIDES}_no_replace BEFORE INSERT ON {OVERRIDES} "
        f"WHEN EXISTS (SELECT 1 FROM {OVERRIDES} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{ENSEMBLE_OVERRIDES_REPLACE_REJECTED}'); END"
    ),
    f"{OVERRIDES}_same_offer": (
        f"CREATE TRIGGER {OVERRIDES}_same_offer BEFORE INSERT ON {OVERRIDES} "
        "WHEN NEW.offer_id IS NOT (SELECT offer_id FROM ensemble_runs "
        "WHERE id = NEW.ensemble_run_id) "
        "OR NEW.offer_id IS NOT (SELECT offer_id FROM applications WHERE id = NEW.application_id) "
        f"BEGIN SELECT RAISE(ABORT, '{ENSEMBLE_OVERRIDES_OFFER_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create ``ensemble_overrides``, its indexes and triggers; add the two adaptation flags."""
    op.create_table(
        OVERRIDES,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("application_id", sa.Text(), sa.ForeignKey("applications.id"), nullable=False),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("ensemble_run_id", sa.Text(), sa.ForeignKey("ensemble_runs.id"), nullable=False),
        sa.Column("from_adapter", sa.Text(), nullable=True),
        sa.Column("to_adapter", sa.Text(), nullable=False),
        sa.Column("adaptation_run_key", sa.Text(), nullable=False),
        sa.Column("chosen_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            f"from_adapter IS NULL OR from_adapter IN {ADAPTERS}",
            name="ck_ensemble_overrides_from",
        ),
        sa.CheckConstraint(f"to_adapter IN {ADAPTERS}", name="ck_ensemble_overrides_to"),
    )
    op.create_index(RUN_INDEX, OVERRIDES, ["ensemble_run_id", "id"])
    op.create_index(APPLICATION_INDEX, OVERRIDES, ["application_id"])
    for statement in TRIGGERS.values():
        op.execute(statement)
    op.execute(
        f"ALTER TABLE {ADAPTATIONS} ADD COLUMN {OVERRIDDEN} INTEGER NOT NULL DEFAULT 0 "
        f"CHECK ({ADAPTATION_OVERRIDDEN_CHECK})"
    )
    op.execute(
        f"ALTER TABLE {ADAPTATIONS} ADD COLUMN {UNJUDGED} INTEGER NOT NULL DEFAULT 0 "
        f"CHECK ({ADAPTATION_UNJUDGED_CHECK})"
    )


def _count(statement: sa.Select[tuple[int]]) -> int:
    return int(op.get_bind().execute(statement).scalar_one())


def downgrade() -> None:
    """Drop the columns and the table; refuse while either holds what it would lose.

    Raises:
        RuntimeError: An override is stored or an adaptation carries a flag; nothing was
            dropped.
    """
    overrides = _count(sa.select(sa.func.count()).select_from(sa.table(OVERRIDES)))
    marked = _count(
        sa.select(sa.func.count())
        .select_from(sa.table(ADAPTATIONS, sa.column(OVERRIDDEN), sa.column(UNJUDGED)))
        .where((sa.column(OVERRIDDEN) != 0) | (sa.column(UNJUDGED) != 0))
    )
    if overrides or marked:
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(ADAPTATIONS, UNJUDGED)
    op.drop_column(ADAPTATIONS, OVERRIDDEN)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(APPLICATION_INDEX, table_name=OVERRIDES)
    op.drop_index(RUN_INDEX, table_name=OVERRIDES)
    op.drop_table(OVERRIDES)
