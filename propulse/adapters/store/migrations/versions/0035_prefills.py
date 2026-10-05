"""What each pre-fill typed where: ``prefills`` (story 6.5).

One row is one pre-fill of one Application's form: ``id`` (UUIDv7, so an Application's latest
pre-fill is its highest id), ``application_id``, ``offer_id``, the ``package_version`` it typed
from, the driver's ``status`` (``NULL`` when nothing reached the driver), ``outcome`` (the
``PrefillOutcome`` as JSON: labels, references and closed reasons, never a typed value) and
``created_at``.

Triggers make the table append-only against data changes (DML), like ``0034``: ``BEFORE
UPDATE``, ``BEFORE DELETE`` and ``BEFORE INSERT`` on an existing id always abort. The abort
messages are shared with the engine, which maps exactly these onto
``PrefillsAppendOnlyViolation``. The table is indexed on (``application_id``, ``id``).

``downgrade`` refuses while the table holds a row.

Revision ID: 0035
Revises: 0034
Create Date: 2026-10-05
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    PREFILLS_DELETE_REJECTED,
    PREFILLS_REPLACE_REJECTED,
    PREFILLS_UPDATE_REJECTED,
)

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "prefills"
INDEX: Final = "ix_prefills_application_id"
DOWNGRADE_REFUSED: Final = "{table} holds rows: refusing to drop it in a downgrade"
TRIGGERS: Final = {
    f"{TABLE}_no_update": (
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{PREFILLS_UPDATE_REJECTED}'); END"
    ),
    f"{TABLE}_no_delete": (
        f"CREATE TRIGGER {TABLE}_no_delete BEFORE DELETE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{PREFILLS_DELETE_REJECTED}'); END"
    ),
    f"{TABLE}_no_replace": (
        f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
        f"WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{PREFILLS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("application_id", sa.Text(), sa.ForeignKey("applications.id"), nullable=False),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("package_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index(INDEX, TABLE, ["application_id", "id"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the table; refuse while it holds a row.

    Raises:
        RuntimeError: The table holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if int(stored.scalar_one()):
        raise RuntimeError(DOWNGRADE_REFUSED.format(table=TABLE))
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_table(TABLE)
