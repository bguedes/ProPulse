"""Generation jobs say who started them and for which text (story 9.4).

``actor`` is ``TEXT NOT NULL DEFAULT 'bruno'`` held by a ``CHECK`` to ``bruno`` or ``system``;
``trigger`` is ``TEXT NOT NULL DEFAULT 'manual'`` held to ``manual`` or ``auto``, and an ``auto``
job is always the ``system``'s. Every stored job was started by Bruno's click, which is what
the defaults say. ``text_hash`` (``TEXT NULL``) is the hash of the Offer's text when the job was
created, so the scheduled run never queues a second job for the same text; ``NULL`` on the jobs
stored before it. ``joined_at`` (``TEXT NULL``) is when Bruno joined an automatic job in
flight: written once, never cleared, the job counting as his from then on.

``downgrade`` drops the columns only while no job was started automatically; otherwise it
refuses, so no stored job changes who it says started it.

Revision ID: 0038
Revises: 0037
Create Date: 2026-10-05
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "generation_jobs"
ACTOR: Final = "actor"
TRIGGER: Final = "trigger"
TEXT_HASH: Final = "text_hash"
JOINED_AT: Final = "joined_at"
DOWNGRADE_REFUSED: Final = (
    "generation_jobs holds automatic jobs: refusing to drop who started them in a downgrade"
)


def upgrade() -> None:
    """Add ``actor``, ``trigger`` (Bruno's click for every stored job), the hash and the join."""
    # Column CHECKs, which SQLite accepts in ADD COLUMN; op.add_column would not render them.
    op.execute(
        f"ALTER TABLE {TABLE} ADD COLUMN {ACTOR} TEXT NOT NULL DEFAULT 'bruno' "
        f"CONSTRAINT ck_generation_jobs_actor CHECK ({ACTOR} IN ('bruno', 'system'))"
    )
    op.execute(
        f"ALTER TABLE {TABLE} ADD COLUMN \"{TRIGGER}\" TEXT NOT NULL DEFAULT 'manual' "
        f"CONSTRAINT ck_generation_jobs_trigger CHECK (\"{TRIGGER}\" = 'manual' "
        f"OR (\"{TRIGGER}\" = 'auto' AND {ACTOR} = 'system'))"
    )
    op.add_column(TABLE, sa.Column(TEXT_HASH, sa.Text(), nullable=True))
    op.add_column(TABLE, sa.Column(JOINED_AT, sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop the four columns; refuse while any job was started automatically.

    Raises:
        RuntimeError: At least one job is the system's; nothing was dropped.
    """
    held = op.get_bind().execute(
        sa.select(sa.func.count())
        .select_from(sa.table(TABLE, sa.column(ACTOR)))
        .where(sa.column(ACTOR) != "bruno")
    )
    if held.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(TABLE, JOINED_AT)
    op.drop_column(TABLE, TEXT_HASH)
    op.drop_column(TABLE, TRIGGER)
    op.drop_column(TABLE, ACTOR)
