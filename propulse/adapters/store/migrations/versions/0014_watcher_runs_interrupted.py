"""A run cut short by an app stop has its own status: ``interrupted`` (story 2.3, review H6).

``watcher_runs.status`` gains ``interrupted`` in ``ck_watcher_runs_status``. SQLite cannot alter
a ``CHECK`` in place, so the table is rebuilt: its append-only triggers are dropped, the rows
are copied into a table with the new constraint, the old table is dropped, the new one renamed,
then the ``started_at`` index and the triggers of ``0010`` are created again. Every other column
and constraint is kept as ``0010`` and ``0011`` left it.

``downgrade`` rebuilds the table with the previous constraint; it refuses while any run is
``interrupted``, so no recorded run is lost or rewritten.

Revision ID: 0014
Revises: 0013
Create Date: 2026-09-28
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    WATCHER_RUNS_DELETE_REJECTED,
    WATCHER_RUNS_REPLACE_REJECTED,
    WATCHER_RUNS_UPDATE_REJECTED,
)

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "watcher_runs"
REBUILT: Final = "watcher_runs_rebuilt"
STARTED_INDEX: Final = "ix_watcher_runs_started_at"
COUNTS: Final = ("messages", "cards", "created", "duplicates", "unparsed", "ignored")
COLUMNS: Final = (
    "id",
    "started_at",
    "finished_at",
    "trigger",
    "status",
    *COUNTS,
    "error_kind",
    "offending_digests",
)
PREVIOUS_STATUSES: Final = (
    "ok",
    "unconfigured",
    "degraded_unreachable",
    "degraded_auth",
    "degraded_config",
    "format_changed",
    "failed",
)
INTERRUPTED: Final = "interrupted"
STATUSES: Final = (*PREVIOUS_STATUSES, INTERRUPTED)
DOWNGRADE_REFUSED: Final = (
    "watcher_runs holds interrupted runs: refusing to drop their status in a downgrade"
)
TRIGGERS: Final = {
    "watcher_runs_no_update": (
        "CREATE TRIGGER watcher_runs_no_update BEFORE UPDATE ON watcher_runs "
        f"BEGIN SELECT RAISE(ABORT, '{WATCHER_RUNS_UPDATE_REJECTED}'); END"
    ),
    "watcher_runs_no_delete": (
        "CREATE TRIGGER watcher_runs_no_delete BEFORE DELETE ON watcher_runs "
        f"BEGIN SELECT RAISE(ABORT, '{WATCHER_RUNS_DELETE_REJECTED}'); END"
    ),
    "watcher_runs_no_replace": (
        "CREATE TRIGGER watcher_runs_no_replace BEFORE INSERT ON watcher_runs "
        "WHEN EXISTS (SELECT 1 FROM watcher_runs WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{WATCHER_RUNS_REPLACE_REJECTED}'); END"
    ),
}


def _rebuild(statuses: Sequence[str]) -> None:
    """Rebuild ``watcher_runs`` with ``statuses`` allowed; rows, index and triggers kept."""
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    allowed = ", ".join(f"'{status}'" for status in statuses)
    op.create_table(
        REBUILT,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("started_at", sa.Text(), nullable=False),
        sa.Column("finished_at", sa.Text(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        *(sa.Column(name, sa.Integer(), nullable=False) for name in COUNTS),
        sa.Column("error_kind", sa.Text(), nullable=True),
        sa.Column("offending_digests", sa.Text(), nullable=True),
        sa.CheckConstraint("trigger IN ('schedule', 'manual')", name="ck_watcher_runs_trigger"),
        sa.CheckConstraint(f"status IN ({allowed})", name="ck_watcher_runs_status"),
        *(sa.CheckConstraint(f"{name} >= 0", name=f"ck_watcher_runs_{name}") for name in COUNTS),
    )
    columns = ", ".join(COLUMNS)
    op.execute(f"INSERT INTO {REBUILT} ({columns}) SELECT {columns} FROM {TABLE}")
    op.drop_index(STARTED_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
    op.rename_table(REBUILT, TABLE)
    op.create_index(STARTED_INDEX, TABLE, ["started_at"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def upgrade() -> None:
    """Allow ``interrupted`` in ``watcher_runs.status``."""
    _rebuild(STATUSES)


def downgrade() -> None:
    """Restore the previous status constraint; refuse while any run is ``interrupted``.

    Raises:
        RuntimeError: At least one run is ``interrupted``; nothing was changed.
    """
    held = op.get_bind().execute(
        sa.select(sa.func.count())
        .select_from(sa.table(TABLE, sa.column("status")))
        .where(sa.column("status") == INTERRUPTED)
    )
    if held.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    _rebuild(PREVIOUS_STATUSES)
