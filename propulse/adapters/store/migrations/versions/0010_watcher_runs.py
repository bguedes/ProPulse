"""Watcher runs: ``watcher_runs`` (story 2.3).

``watcher_runs`` holds one row per Watcher run: ``id`` (UUIDv7), ``started_at`` and
``finished_at`` (UTC ISO-8601), ``trigger`` (``schedule`` or ``manual``), ``status`` (``ok``,
``unconfigured``, ``degraded_unreachable``, ``degraded_auth``, ``degraded_config``,
``format_changed`` or ``failed``), the counts ``messages``, ``cards``, ``created``,
``duplicates``, ``unparsed`` and ``ignored``, and ``error_kind``. The
Source state and the last successful pull are derived from these rows. No address, subject or
body is stored.

Triggers make the table append-only against data changes (DML): ``BEFORE UPDATE`` and
``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id, so
``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared with the engine,
which maps exactly these onto ``WatcherRunsAppendOnlyViolation``.

``downgrade`` refuses while the table holds a row.

Revision ID: 0010
Revises: 0009
Create Date: 2026-09-24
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

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "watcher_runs"
STARTED_INDEX: Final = "ix_watcher_runs_started_at"
COUNTS: Final = ("messages", "cards", "created", "duplicates", "unparsed", "ignored")
DOWNGRADE_REFUSED: Final = "watcher_runs holds rows: refusing to drop them in a downgrade"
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


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("started_at", sa.Text(), nullable=False),
        sa.Column("finished_at", sa.Text(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        *(sa.Column(name, sa.Integer(), nullable=False) for name in COUNTS),
        sa.Column("error_kind", sa.Text(), nullable=True),
        sa.CheckConstraint("trigger IN ('schedule', 'manual')", name="ck_watcher_runs_trigger"),
        sa.CheckConstraint(
            "status IN ('ok', 'unconfigured', 'degraded_unreachable', 'degraded_auth', "
            "'degraded_config', 'format_changed', 'failed')",
            name="ck_watcher_runs_status",
        ),
        *(sa.CheckConstraint(f"{name} >= 0", name=f"ck_watcher_runs_{name}") for name in COUNTS),
    )
    op.create_index(STARTED_INDEX, TABLE, ["started_at"])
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
    op.drop_index(STARTED_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
