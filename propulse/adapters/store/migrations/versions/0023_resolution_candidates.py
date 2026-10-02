"""Resolution attempts and their candidates (story 8.3b, ADR-0010).

``resolution_attempts``: one row per resolution run of an Offer against a registry employer:
``id`` (UUIDv7), ``offer_id`` (references ``offers``), ``run_key`` (unique), ``input_hash``,
``employer`` (the registry entry's name), ``status`` (``candidates_found``,
``not_found_on_employer_site`` or ``employer_unreachable``), ``cause`` (the index's named
cause, or ``NULL``), ``postings_seen`` and ``created_at``.

``resolution_candidates``: the attempt's proposals, best first: ``id`` (UUIDv7),
``attempt_id`` (references ``resolution_attempts``), ``rank`` (1 to 3, unique per attempt),
``title``, ``location`` (``NULL`` when the index gave none), ``url`` and ``similarity``, an
integer per mille from 0 to 1000.

Triggers make both tables append-only against data changes (DML), like ``0022``: ``BEFORE
UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id, so
``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared with the engine,
which maps exactly these onto ``ResolutionsAppendOnlyViolation``.

``downgrade`` refuses while either table holds a row.

Revision ID: 0023
Revises: 0022
Create Date: 2026-10-02
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    RESOLUTION_ATTEMPTS_DELETE_REJECTED,
    RESOLUTION_ATTEMPTS_REPLACE_REJECTED,
    RESOLUTION_ATTEMPTS_UPDATE_REJECTED,
    RESOLUTION_CANDIDATES_DELETE_REJECTED,
    RESOLUTION_CANDIDATES_REPLACE_REJECTED,
    RESOLUTION_CANDIDATES_UPDATE_REJECTED,
)

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ATTEMPTS: Final = "resolution_attempts"
CANDIDATES: Final = "resolution_candidates"
OFFER_INDEX: Final = "ix_resolution_attempts_offer_id"
ATTEMPT_INDEX: Final = "ix_resolution_candidates_attempt_id"
DOWNGRADE_REFUSED: Final = (
    "resolution_attempts or resolution_candidates holds rows: refusing to drop them in a downgrade"
)
STATUSES: Final = ("candidates_found", "not_found_on_employer_site", "employer_unreachable")
MAX_RANK: Final = 3
PER_MILLE: Final = 1000


def _triggers(table: str, update: str, delete: str, replace: str) -> dict[str, str]:
    """The three append-only triggers of ``table``, by name."""
    return {
        f"{table}_no_update": (
            f"CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table} "
            f"BEGIN SELECT RAISE(ABORT, '{update}'); END"
        ),
        f"{table}_no_delete": (
            f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} "
            f"BEGIN SELECT RAISE(ABORT, '{delete}'); END"
        ),
        f"{table}_no_replace": (
            f"CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table} "
            f"WHEN EXISTS (SELECT 1 FROM {table} WHERE id = NEW.id) "
            f"BEGIN SELECT RAISE(ABORT, '{replace}'); END"
        ),
    }


TRIGGERS: Final = {
    **_triggers(
        ATTEMPTS,
        RESOLUTION_ATTEMPTS_UPDATE_REJECTED,
        RESOLUTION_ATTEMPTS_DELETE_REJECTED,
        RESOLUTION_ATTEMPTS_REPLACE_REJECTED,
    ),
    **_triggers(
        CANDIDATES,
        RESOLUTION_CANDIDATES_UPDATE_REJECTED,
        RESOLUTION_CANDIDATES_DELETE_REJECTED,
        RESOLUTION_CANDIDATES_REPLACE_REJECTED,
    ),
}


def _within(column: str, values: Sequence[str]) -> str:
    """The check that ``column`` holds one of ``values``."""
    allowed = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({allowed})"


def upgrade() -> None:
    """Create both tables, their indexes and their append-only triggers."""
    op.create_table(
        ATTEMPTS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False, unique=True),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("employer", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("cause", sa.Text(), nullable=True),
        sa.Column("postings_seen", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.CheckConstraint(_within("status", STATUSES), name="ck_resolution_attempts_status"),
        sa.CheckConstraint("postings_seen >= 0", name="ck_resolution_attempts_postings_seen"),
    )
    op.create_index(OFFER_INDEX, ATTEMPTS, ["offer_id"])
    op.create_table(
        CANDIDATES,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("attempt_id", sa.Text(), sa.ForeignKey("resolution_attempts.id"), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("similarity", sa.Integer(), nullable=False),
        sa.CheckConstraint(f"rank BETWEEN 1 AND {MAX_RANK}", name="ck_resolution_candidates_rank"),
        sa.CheckConstraint(
            f"similarity BETWEEN 0 AND {PER_MILLE}", name="ck_resolution_candidates_similarity"
        ),
        sa.UniqueConstraint("attempt_id", "rank", name="uq_resolution_candidates_rank"),
    )
    op.create_index(ATTEMPT_INDEX, CANDIDATES, ["attempt_id"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def _count(table: str) -> int:
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(table)))
    return int(stored.scalar_one())


def downgrade() -> None:
    """Drop both tables; refuse while either holds a row.

    Raises:
        RuntimeError: A table holds at least one row; nothing was dropped.
    """
    if _count(ATTEMPTS) or _count(CANDIDATES):
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(ATTEMPT_INDEX, table_name=CANDIDATES)
    op.drop_table(CANDIDATES)
    op.drop_index(OFFER_INDEX, table_name=ATTEMPTS)
    op.drop_table(ATTEMPTS)
