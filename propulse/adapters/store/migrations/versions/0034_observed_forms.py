"""Field lists read from the employers' forms: ``observed_forms`` (story 6.4).

One row is one storable read of one form: ``id`` (UUIDv7, so a key's latest list is its highest
id), the key ``ats``, ``employer`` and ``form`` (the normalised apply-URL form,
``propulse.domain.form_keys``), the ``host`` read, ``observed_at``, the ``offer_id`` whose read
produced it, ``field_list`` (the observed ``AtsTarget`` as JSON), ``controls`` (the
``ObservedForm`` as JSON, for story 6.5's mapping) and ``controls_truncated``. A read that is not
``ok``, whose controls were truncated, or that leaves no field is never stored.

Triggers make the table append-only against data changes (DML), like ``0033``: ``BEFORE
UPDATE``, ``BEFORE DELETE`` and ``BEFORE INSERT`` on an existing id always abort. The abort
messages are shared with the engine, which maps exactly these onto
``ObservedFormsAppendOnlyViolation``. The table is indexed on (``ats``, ``employer``, ``form``,
``id``).

``downgrade`` refuses while the table holds a row.

Revision ID: 0034
Revises: 0033
Create Date: 2026-10-05
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    OBSERVED_FORMS_DELETE_REJECTED,
    OBSERVED_FORMS_REPLACE_REJECTED,
    OBSERVED_FORMS_UPDATE_REJECTED,
)

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "observed_forms"
INDEX: Final = "ix_observed_forms_key_id"
DOWNGRADE_REFUSED: Final = "{table} holds rows: refusing to drop it in a downgrade"
TRIGGERS: Final = {
    f"{TABLE}_no_update": (
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{OBSERVED_FORMS_UPDATE_REJECTED}'); END"
    ),
    f"{TABLE}_no_delete": (
        f"CREATE TRIGGER {TABLE}_no_delete BEFORE DELETE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{OBSERVED_FORMS_DELETE_REJECTED}'); END"
    ),
    f"{TABLE}_no_replace": (
        f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
        f"WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{OBSERVED_FORMS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("ats", sa.Text(), nullable=False),
        sa.Column("employer", sa.Text(), nullable=False),
        sa.Column("form", sa.Text(), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.Text(), nullable=False),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("field_list", sa.Text(), nullable=False),
        sa.Column("controls", sa.Text(), nullable=False),
        sa.Column("controls_truncated", sa.Boolean(), nullable=False),
    )
    op.create_index(INDEX, TABLE, ["ats", "employer", "form", "id"])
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
