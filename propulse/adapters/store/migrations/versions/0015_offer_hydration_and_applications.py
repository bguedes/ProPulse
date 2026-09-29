"""Offers take a pasted apply URL, and each hydrated Offer has an Application (story 3.2).

``offers.apply_url`` is a nullable ``TEXT``: the apply URL Bruno pasted with an Offer's text,
stored as given and never fetched.

``applications`` holds one row per Offer: ``id`` (UUIDv7), ``offer_id`` (references ``offers``,
unique: one Application per Offer), ``status`` (held by ``ck_applications_status`` to the closed
``ApplicationStatus`` enum) and ``created_at``, set by SQLite (UTC ISO-8601 with a trailing
``Z``). The pipeline creates the row at the Offer's first hydration; every Offer already
hydrated here (``pasted`` or ``driven``) gets its ``identified`` row in this upgrade.

``downgrade`` refuses while ``applications`` holds a row, and while an Offer has an apply URL,
so neither is lost.

Revision ID: 0015
Revises: 0014
Create Date: 2026-09-28
"""

import secrets
import time
import uuid
from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OFFERS: Final = "offers"
APPLY_URL: Final = "apply_url"
TABLE: Final = "applications"
STATUSES: Final = (
    "identified",
    "package_ready",
    "submitted_manually",
    "silent",
    "interview",
    "rejected",
    "offer_received",
)
INITIAL_STATUS: Final = "identified"
HYDRATED: Final = ("pasted", "driven")
NOW_SQL: Final = "(strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
DOWNGRADE_REFUSED: Final = (
    "applications holds rows, or offers holds apply URLs: refusing to drop them in a downgrade"
)


def _uuid7(unix_ms: int, sequence: int) -> str:
    """A UUIDv7 (RFC 9562), frozen here so the migration never follows app code.

    ``sequence`` fills the top of ``rand_a``, so the ids of one backfill sort in order.
    """
    rand_a = (sequence & 0xFF) << 4 | secrets.randbits(4)
    value = (unix_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | secrets.randbits(62)
    return str(uuid.UUID(int=value))


def _backfill() -> None:
    """One ``identified`` Application per Offer already hydrated."""
    bind = op.get_bind()
    offers = sa.table(OFFERS, sa.column("id"), sa.column("hydration"))
    hydrated = bind.execute(
        sa.select(offers.c.id).where(offers.c.hydration.in_(HYDRATED)).order_by(offers.c.id)
    ).scalars()
    now_ms = time.time_ns() // 1_000_000
    rows = [
        {
            "id": _uuid7(now_ms + index // 256, index % 256),
            "offer_id": offer_id,
            "status": INITIAL_STATUS,
        }
        for index, offer_id in enumerate(hydrated)
    ]
    if rows:
        applications = sa.table(TABLE, sa.column("id"), sa.column("offer_id"), sa.column("status"))
        bind.execute(sa.insert(applications), rows)


def upgrade() -> None:
    """Add ``offers.apply_url``, create ``applications`` and backfill it."""
    op.add_column(OFFERS, sa.Column(APPLY_URL, sa.Text(), nullable=True))
    allowed = ", ".join(f"'{status}'" for status in STATUSES)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False, unique=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False, server_default=sa.text(NOW_SQL)),
        sa.CheckConstraint(f"status IN ({allowed})", name="ck_applications_status"),
    )
    _backfill()


def downgrade() -> None:
    """Drop the table and the column; refuse while either holds data.

    Raises:
        RuntimeError: An Application exists, or an Offer has an apply URL; nothing was dropped.
    """
    bind = op.get_bind()
    stored = bind.execute(sa.select(sa.func.count()).select_from(sa.table(TABLE))).scalar_one()
    urls = bind.execute(
        sa.select(sa.func.count())
        .select_from(sa.table(OFFERS, sa.column(APPLY_URL)))
        .where(sa.column(APPLY_URL).is_not(None))
    ).scalar_one()
    if stored or urls:
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_table(TABLE)
    op.drop_column(OFFERS, APPLY_URL)
