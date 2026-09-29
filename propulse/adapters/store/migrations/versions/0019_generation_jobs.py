"""Generation jobs and their events (story 3.7).

``generation_jobs`` holds one row per generation job: ``id`` (UUIDv7), ``offer_id``
(references ``offers``), ``display_no`` (the Offer's number, for the annotations), ``force``
and ``resumed`` (0 or 1), ``status`` (``queued``, ``running`` or ``finished``), ``result`` and
``reason`` (set exactly when the job is finished), ``summary`` (a JSON object of counts),
``created_at`` and ``finished_at`` (set exactly when the job is finished, too). A partial
unique index on ``offer_id`` where the status is ``queued`` or ``running`` holds at most one
job in flight per Offer.

``job_events`` holds each job's events: ``id`` (UUIDv7), ``job_id`` (references
``generation_jobs``), ``seq`` (from 1, unique per job), ``stage``, ``status`` (``running``,
``ok``, ``degraded`` or ``failed``), ``annotation`` and ``at``. Triggers make it append-only
against data changes (DML): ``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE
INSERT`` aborts on an existing id or ``(job_id, seq)``, so ``INSERT OR REPLACE`` cannot overwrite
an event. The abort messages are shared with the engine, which maps exactly these onto
``JobEventsAppendOnlyViolation``.

``downgrade`` refuses while ``generation_jobs`` holds a row.

Revision ID: 0019
Revises: 0018
Create Date: 2026-09-29
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    JOB_EVENTS_DELETE_REJECTED,
    JOB_EVENTS_REPLACE_REJECTED,
    JOB_EVENTS_UPDATE_REJECTED,
)

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOBS: Final = "generation_jobs"
EVENTS: Final = "job_events"
IN_FLIGHT_INDEX: Final = "ux_generation_jobs_in_flight"
OFFER_INDEX: Final = "ix_generation_jobs_offer_id"
STATUS_INDEX: Final = "ix_generation_jobs_status"
IN_FLIGHT_SQL: Final = "status IN ('queued', 'running')"
DOWNGRADE_REFUSED: Final = "generation_jobs holds rows: refusing to drop them in a downgrade"
TRIGGERS: Final = {
    "job_events_no_update": (
        "CREATE TRIGGER job_events_no_update BEFORE UPDATE ON job_events "
        f"BEGIN SELECT RAISE(ABORT, '{JOB_EVENTS_UPDATE_REJECTED}'); END"
    ),
    "job_events_no_delete": (
        "CREATE TRIGGER job_events_no_delete BEFORE DELETE ON job_events "
        f"BEGIN SELECT RAISE(ABORT, '{JOB_EVENTS_DELETE_REJECTED}'); END"
    ),
    "job_events_no_replace": (
        "CREATE TRIGGER job_events_no_replace BEFORE INSERT ON job_events "
        "WHEN EXISTS (SELECT 1 FROM job_events WHERE id = NEW.id "
        "OR (job_id = NEW.job_id AND seq = NEW.seq)) "
        f"BEGIN SELECT RAISE(ABORT, '{JOB_EVENTS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create both tables, their indexes and the events' append-only triggers."""
    op.create_table(
        JOBS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("display_no", sa.Integer(), nullable=False),
        sa.Column("force", sa.Integer(), nullable=False),
        sa.Column("resumed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("result", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("finished_at", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'finished')", name="ck_generation_jobs_status"
        ),
        sa.CheckConstraint(
            "result IS NULL OR result IN ('ok', 'degraded', 'failed')",
            name="ck_generation_jobs_result",
        ),
        sa.CheckConstraint(
            "(status = 'finished') = (result IS NOT NULL)", name="ck_generation_jobs_finished"
        ),
        sa.CheckConstraint(
            "(status = 'finished') = (finished_at IS NOT NULL)",
            name="ck_generation_jobs_finished_at",
        ),
        sa.CheckConstraint(
            "force IN (0, 1) AND resumed IN (0, 1)", name="ck_generation_jobs_flags"
        ),
        sa.CheckConstraint("display_no > 0", name="ck_generation_jobs_display_no"),
    )
    op.create_index(OFFER_INDEX, JOBS, ["offer_id"])
    op.create_index(STATUS_INDEX, JOBS, ["status"])
    op.create_index(
        IN_FLIGHT_INDEX, JOBS, ["offer_id"], unique=True, sqlite_where=sa.text(IN_FLIGHT_SQL)
    )
    op.create_table(
        EVENTS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("job_id", sa.Text(), sa.ForeignKey(f"{JOBS}.id"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("annotation", sa.Text(), nullable=False),
        sa.Column("at", sa.Text(), nullable=False),
        sa.UniqueConstraint("job_id", "seq", name="uq_job_events_seq"),
        sa.CheckConstraint("seq > 0", name="ck_job_events_seq"),
        sa.CheckConstraint(
            "status IN ('running', 'ok', 'degraded', 'failed')", name="ck_job_events_status"
        ),
    )
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop both tables; refuse while a job is stored.

    Raises:
        RuntimeError: ``generation_jobs`` holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(JOBS)))
    if stored.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_table(EVENTS)
    op.drop_index(IN_FLIGHT_INDEX, table_name=JOBS)
    op.drop_index(STATUS_INDEX, table_name=JOBS)
    op.drop_index(OFFER_INDEX, table_name=JOBS)
    op.drop_table(JOBS)
