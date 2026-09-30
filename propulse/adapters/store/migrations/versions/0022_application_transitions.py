"""The Applications' transitions: ``application_transitions`` (story 3.11, AD-17).

One row per named action applied to an Application: ``id`` (UUIDv7), ``application_id``
(references ``applications``), ``action`` (``mark_submitted``, the only one so far),
``from_status`` and ``to_status`` (held to the closed ``ApplicationStatus`` enum),
``package_version`` (the frozen package the action names; never ``NULL`` for
``mark_submitted``) and ``at``. Triggers make it append-only against data changes (DML), like
``0009`` and ``0021``: ``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE
INSERT`` aborts on an existing id, so ``INSERT OR REPLACE`` cannot overwrite a row. The abort
messages are shared with the engine, which maps exactly these onto
``ApplicationTransitionsAppendOnlyViolation``. A partial unique index on ``application_id``
where ``action = 'mark_submitted'`` holds one submission per Application.

``downgrade`` refuses while the table holds a row.

Revision ID: 0022
Revises: 0021
Create Date: 2026-09-30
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

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "application_transitions"
APPLICATION_INDEX: Final = "ix_application_transitions_application_id"
SUBMITTED_INDEX: Final = "ux_application_transitions_submitted"
DOWNGRADE_REFUSED: Final = (
    "application_transitions holds rows: refusing to drop them in a downgrade"
)
STATUSES: Final = (
    "identified",
    "package_ready",
    "submitted_manually",
    "silent",
    "interview",
    "rejected",
    "offer_received",
)
ACTIONS: Final = ("mark_submitted",)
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


def _within(column: str, values: Sequence[str]) -> str:
    """The check that ``column`` holds one of ``values``."""
    allowed = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({allowed})"


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("application_id", sa.Text(), sa.ForeignKey("applications.id"), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=False),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("package_version", sa.Integer(), nullable=True),
        sa.Column("at", sa.Text(), nullable=False),
        sa.CheckConstraint(_within("action", ACTIONS), name="ck_application_transitions_action"),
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
    op.create_index(APPLICATION_INDEX, TABLE, ["application_id"])
    op.create_index(
        SUBMITTED_INDEX,
        TABLE,
        ["application_id"],
        unique=True,
        sqlite_where=sa.text("action = 'mark_submitted'"),
    )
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
    op.drop_index(SUBMITTED_INDEX, table_name=TABLE)
    op.drop_index(APPLICATION_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
