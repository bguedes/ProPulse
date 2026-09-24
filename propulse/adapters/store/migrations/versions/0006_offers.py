"""The ``offers`` table, shared by every source (stories 2.3 and 2.10).

One row per Offer: ``id`` (UUIDv7), ``display_no`` (monotonic from 1), ``source``,
``native_id``, ``title``, ``company``, ``location``, ``posted_date`` (ISO date or ``NULL``),
``listing_url``, ``snippet``, ``fingerprint``, ``hydration``, ``description`` (the full text,
or ``NULL``) and ``first_seen_at``. The whole database is encrypted, so the text is encrypted at
rest like everything else.

Unique indexes back both deduplication keys a writer relies on: (``source``, ``native_id``),
and ``display_no``. The fingerprint, the secondary key, has a plain index.

``downgrade`` refuses while any Offer is stored.

Revision ID: 0006
Revises: 0005
Create Date: 2026-09-24
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "offers"
SOURCE_NATIVE_INDEX: Final = "uq_offers_source_native_id"
DISPLAY_NO_INDEX: Final = "uq_offers_display_no"
FINGERPRINT_INDEX: Final = "ix_offers_fingerprint"
DOWNGRADE_REFUSED: Final = "offers holds stored Offers: refusing to drop it in a downgrade"


def upgrade() -> None:
    """Create ``offers`` and its three indexes."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("display_no", sa.Integer(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("native_id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("posted_date", sa.Text(), nullable=True),
        sa.Column("listing_url", sa.Text(), nullable=False),
        sa.Column("snippet", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("hydration", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("first_seen_at", sa.Text(), nullable=False),
        sa.CheckConstraint("display_no > 0", name="ck_offers_display_no"),
        sa.CheckConstraint(
            "hydration IN ('snippet_only', 'driven', 'pasted')", name="ck_offers_hydration"
        ),
    )
    op.create_index(SOURCE_NATIVE_INDEX, TABLE, ["source", "native_id"], unique=True)
    op.create_index(DISPLAY_NO_INDEX, TABLE, ["display_no"], unique=True)
    op.create_index(FINGERPRINT_INDEX, TABLE, ["fingerprint"])


def downgrade() -> None:
    """Drop ``offers``; refuse while any Offer is stored.

    Raises:
        RuntimeError: ``offers`` holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if stored.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_index(FINGERPRINT_INDEX, table_name=TABLE)
    op.drop_index(DISPLAY_NO_INDEX, table_name=TABLE)
    op.drop_index(SOURCE_NATIVE_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
