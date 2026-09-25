"""Bruno's settings: ``settings`` (story 2.5, AD-23).

``settings`` holds one row per setting: ``key`` (the primary key, for example ``ui``), ``value``
(a JSON document, as TEXT) and ``updated_at`` (UTC ISO-8601). A write replaces the row of its
key. The table lives in the encrypted store like every other; it holds preferences, never a
secret.

``downgrade`` drops the table only while it is empty; otherwise it refuses, so no setting is
lost.

Revision ID: 0012
Revises: 0011
Create Date: 2026-09-25
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "settings"
DOWNGRADE_REFUSED: Final = "settings holds rows: refusing to drop them in a downgrade"


def upgrade() -> None:
    """Create the table."""
    op.create_table(
        TABLE,
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.CheckConstraint("json_valid(value)", name="ck_settings_value_json"),
    )


def downgrade() -> None:
    """Drop the table; refuse while it holds a row.

    Raises:
        RuntimeError: At least one setting is stored; nothing was dropped.
    """
    held = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if held.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_table(TABLE)
