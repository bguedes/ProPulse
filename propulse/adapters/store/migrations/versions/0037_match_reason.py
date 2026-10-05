"""A clear match confirms itself, and can be taken back (story 9.3).

``posting_match_decisions.reason`` is ``TEXT NULL``. Its ``CHECK`` ties each reason to its one
decision and actor: ``clear_match`` only on a ``confirmed`` decision by ``system`` (a clear
match confirmed automatically), ``overrides_clear_match`` only on a ``rejected`` decision by
``bruno`` (he set such a match aside). Every stored decision keeps ``NULL``. Adding a column
changes no row, so the append-only triggers of ``0025`` are untouched.

``posting_reads.published_on`` (``TEXT NULL``, ``YYYY-MM-DD``) is the day the posting was
published, when its source says it: what a thin snippet's match is checked against.

``application_transitions`` accepts a second action, ``posting_rejected``: the Application goes
back to ``identified`` when its posting confirmed automatically is set aside. SQLite cannot
change a table's ``CHECK``, so the table is rebuilt with its rows, its two indexes and its
append-only triggers, as ``0022`` made them.

``downgrade`` refuses while a decision has a reason or a transition is ``posting_rejected``;
otherwise it drops the two columns and rebuilds the transitions with ``mark_submitted`` alone.

Revision ID: 0037
Revises: 0036
Create Date: 2026-10-05
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    APPLICATION_TRANSITIONS_DELETE_REJECTED,
    APPLICATION_TRANSITIONS_REPLACE_REJECTED,
    APPLICATION_TRANSITIONS_UPDATE_REJECTED,
)

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DECISIONS: Final = "posting_match_decisions"
REASON: Final = "reason"
REASON_CHECK: Final = (
    f"{REASON} IS NULL "
    f"OR ({REASON} = 'clear_match' AND decision = 'confirmed' AND actor = 'system') "
    f"OR ({REASON} = 'overrides_clear_match' AND decision = 'rejected' AND actor = 'bruno')"
)
READS: Final = "posting_reads"
PUBLISHED: Final = "published_on"
TRANSITIONS: Final = "application_transitions"
OLD_TRANSITIONS: Final = "application_transitions_before_0037"
APPLICATION_INDEX: Final = "ix_application_transitions_application_id"
SUBMITTED_INDEX: Final = "ux_application_transitions_submitted"
COLUMNS: Final = "id, application_id, action, from_status, to_status, package_version, at"
STATUSES: Final = (
    "identified",
    "package_ready",
    "submitted_manually",
    "silent",
    "interview",
    "rejected",
    "offer_received",
)
BEFORE: Final = ("mark_submitted",)
AFTER: Final = ("mark_submitted", "posting_rejected")
TRIGGERS: Final = {
    "application_transitions_no_update": (
        "CREATE TRIGGER application_transitions_no_update BEFORE UPDATE ON "
        "application_transitions "
        f"BEGIN SELECT RAISE(ABORT, '{APPLICATION_TRANSITIONS_UPDATE_REJECTED}'); END"
    ),
    "application_transitions_no_delete": (
        "CREATE TRIGGER application_transitions_no_delete BEFORE DELETE ON "
        "application_transitions "
        f"BEGIN SELECT RAISE(ABORT, '{APPLICATION_TRANSITIONS_DELETE_REJECTED}'); END"
    ),
    "application_transitions_no_replace": (
        "CREATE TRIGGER application_transitions_no_replace BEFORE INSERT ON "
        "application_transitions "
        "WHEN EXISTS (SELECT 1 FROM application_transitions WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{APPLICATION_TRANSITIONS_REPLACE_REJECTED}'); END"
    ),
}
DOWNGRADE_REFUSED: Final = (
    "posting_match_decisions or application_transitions hold story 9.3 rows: refusing to drop "
    "them in a downgrade"
)


def _within(column: str, values: Sequence[str]) -> str:
    allowed = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({allowed})"


def _rebuild_transitions(actions: Sequence[str]) -> None:
    """Rebuild ``application_transitions`` with ``actions`` allowed, its rows kept."""
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(SUBMITTED_INDEX, table_name=TRANSITIONS)
    op.drop_index(APPLICATION_INDEX, table_name=TRANSITIONS)
    op.rename_table(TRANSITIONS, OLD_TRANSITIONS)
    op.create_table(
        TRANSITIONS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("application_id", sa.Text(), sa.ForeignKey("applications.id"), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=False),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("package_version", sa.Integer(), nullable=True),
        sa.Column("at", sa.Text(), nullable=False),
        sa.CheckConstraint(_within("action", actions), name="ck_application_transitions_action"),
        sa.CheckConstraint(
            _within("from_status", STATUSES), name="ck_application_transitions_from_status"
        ),
        sa.CheckConstraint(
            _within("to_status", STATUSES), name="ck_application_transitions_to_status"
        ),
        sa.CheckConstraint(
            "package_version IS NULL OR package_version >= 1",
            name="ck_application_transitions_version",
        ),
        sa.CheckConstraint(
            "action <> 'mark_submitted' OR package_version IS NOT NULL",
            name="ck_application_transitions_submitted_version",
        ),
    )
    op.execute(
        f"INSERT INTO {TRANSITIONS} ({COLUMNS}) SELECT {COLUMNS} FROM {OLD_TRANSITIONS}"  # noqa: S608 - constants
    )
    op.drop_table(OLD_TRANSITIONS)
    op.create_index(APPLICATION_INDEX, TRANSITIONS, ["application_id"])
    op.create_index(
        SUBMITTED_INDEX,
        TRANSITIONS,
        ["application_id"],
        unique=True,
        sqlite_where=sa.text("action = 'mark_submitted'"),
    )
    for statement in TRIGGERS.values():
        op.execute(statement)


def upgrade() -> None:
    """Add ``reason`` and ``published_on``; allow ``posting_rejected`` transitions."""
    # A column CHECK, which SQLite accepts in ADD COLUMN; op.add_column would not render it.
    op.execute(
        f"ALTER TABLE {DECISIONS} ADD COLUMN {REASON} TEXT "
        f"CONSTRAINT ck_posting_match_decisions_reason CHECK ({REASON_CHECK})"
    )
    op.add_column(READS, sa.Column(PUBLISHED, sa.Text(), nullable=True))
    _rebuild_transitions(AFTER)


def _count(statement: str) -> int:
    return int(op.get_bind().execute(sa.text(statement)).scalar_one())


def downgrade() -> None:
    """Undo the upgrade; refuse while a story 9.3 row is stored.

    Raises:
        RuntimeError: A decision has a reason or a transition is ``posting_rejected``; nothing
            was dropped.
    """
    held = _count(f"SELECT count(*) FROM {DECISIONS} WHERE {REASON} IS NOT NULL")  # noqa: S608
    held += _count(f"SELECT count(*) FROM {TRANSITIONS} WHERE action = 'posting_rejected'")  # noqa: S608
    if held:
        raise RuntimeError(DOWNGRADE_REFUSED)
    _rebuild_transitions(BEFORE)
    op.drop_column(READS, PUBLISHED)
    op.drop_column(DECISIONS, REASON)
