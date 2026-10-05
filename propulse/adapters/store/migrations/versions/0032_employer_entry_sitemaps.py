"""A pasted apply URL proposes its employer: the sitemaps an accepted entry found (story 8.6b).

``employer_entry_sitemaps``: one row per first contact with the host of an entry accepted from a
pasted URL: ``id`` (UUIDv7), ``entry_id`` (the ``accepted`` declaration, checked by trigger),
``host``, ``sitemaps`` (JSON: the ``Sitemap:`` URLs its ``robots.txt`` listed on that host,
``[]`` when none) and ``found_at``. The latest row of an entry is what it records; a ``generic``
entry is read through those sitemaps.

Triggers make the table append-only against data changes (DML), like ``0031``: ``BEFORE
UPDATE``, ``BEFORE DELETE`` and ``BEFORE INSERT`` on an existing id always abort, and so does
an insert naming no ``accepted`` declaration, one whose entry was revoked, or a host that is not
the entry's own. The abort messages are shared with the engine,
which maps exactly these onto ``EmployerRegistryAppendOnlyViolation``.

``downgrade`` refuses while the table holds a row.

Revision ID: 0032
Revises: 0031
Create Date: 2026-10-05
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    ENTRY_SITEMAPS_DELETE_REJECTED,
    ENTRY_SITEMAPS_ENTRY_REJECTED,
    ENTRY_SITEMAPS_REPLACE_REJECTED,
    ENTRY_SITEMAPS_UPDATE_REJECTED,
)

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "employer_entry_sitemaps"
INDEX: Final = "ix_employer_entry_sitemaps_entry_id_id"
DOWNGRADE_REFUSED: Final = "{table} holds rows: refusing to drop it in a downgrade"
TRIGGERS: Final = {
    f"{TABLE}_no_update": (
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{ENTRY_SITEMAPS_UPDATE_REJECTED}'); END"
    ),
    f"{TABLE}_no_delete": (
        f"CREATE TRIGGER {TABLE}_no_delete BEFORE DELETE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{ENTRY_SITEMAPS_DELETE_REJECTED}'); END"
    ),
    f"{TABLE}_no_replace": (
        f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
        f"WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{ENTRY_SITEMAPS_REPLACE_REJECTED}'); END"
    ),
    f"{TABLE}_names_accepted": (
        f"CREATE TRIGGER {TABLE}_names_accepted BEFORE INSERT ON {TABLE} "
        "WHEN NOT EXISTS (SELECT 1 FROM employer_declarations "
        "WHERE id = NEW.entry_id AND action = 'accepted' "
        "AND lower(json_extract(entry, '$.host')) = lower(NEW.host)) "
        "OR EXISTS (SELECT 1 FROM employer_declarations "
        "WHERE entry_id = NEW.entry_id AND action = 'revoked') "
        f"BEGIN SELECT RAISE(ABORT, '{ENTRY_SITEMAPS_ENTRY_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("entry_id", sa.Text(), sa.ForeignKey("employer_declarations.id"), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("sitemaps", sa.Text(), nullable=False),
        sa.Column("found_at", sa.Text(), nullable=False),
    )
    op.create_index(INDEX, TABLE, ["entry_id", "id"])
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
