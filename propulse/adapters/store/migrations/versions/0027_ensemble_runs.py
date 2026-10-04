"""Ensemble runs and their candidates: the Judge's decision, persisted (story 4.3).

``ensemble_runs``: one row per Ensemble run of an Offer: ``id`` (UUIDv7), ``offer_id``
(references ``offers``), ``run_key`` (the whole run's key, stage ``ensemble``; not unique, since
a re-run on the same inputs is stored as a run of its own), ``config_version``, ``status``
(``ok``, ``degraded``, ``no_survivor`` or ``judge_unavailable``), ``reason`` (why it is not
``ok``, ``NULL`` exactly when it is, at most 600 characters), ``winner`` (the Judge's pick,
``NULL`` without one), ``rationale`` (the Judge's one line, ``NULL`` exactly when there is no
winner), ``judge_failure`` (why the Judge gave no decision, set exactly when the status is
``judge_unavailable``), ``judge_duration_ms``, ``judge_order`` (JSON: the adapters in the
order the Judge was shown them, empty when it was not called) and ``created_at``.

``run_key`` is not indexed, by design: nothing reads a run by its key (the latest run of an
Offer is read by ``offer_id``). Offers are never deleted, so the foreign keys carry no ``ON
DELETE``: a future story that deletes Offers must decide what becomes of these append-only
rows.

``ensemble_candidates``: one row per adapter that ran: ``id`` (UUIDv7), ``run_id`` (references
``ensemble_runs``), ``adapter`` (unique per run), ``outcome`` (``kept``, ``discarded`` or
``dropped``), ``cv_document`` (the survivor's CV as JSON, ``NULL`` unless kept: the database
file is encrypted, as for the adaptations), the three Judge scores ``keyword_recall``,
``narrative_coherence`` and ``tone_alignment`` and the computed
``section_header_regularity`` (integers 0 to 100, ``NULL`` when not scored),
``factual_preservation`` (``enforced`` for a kept row, ``NULL`` otherwise), ``verdict`` (the
Judge's one line), ``gate_failures`` (JSON: each gate with its rule codes), ``drop_reason``,
``missing_keywords`` (JSON), ``duration_ms`` and ``gate_duration_ms``.

Triggers make both tables append-only against data changes (DML), like ``0023``: ``BEFORE
UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id, so
``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared with the engine,
which maps exactly these onto ``EnsembleRunsAppendOnlyViolation``.

``downgrade`` refuses while either table holds a row.

Revision ID: 0027
Revises: 0026
Create Date: 2026-10-03
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    ENSEMBLE_CANDIDATES_DELETE_REJECTED,
    ENSEMBLE_CANDIDATES_REPLACE_REJECTED,
    ENSEMBLE_CANDIDATES_UPDATE_REJECTED,
    ENSEMBLE_RUNS_DELETE_REJECTED,
    ENSEMBLE_RUNS_REPLACE_REJECTED,
    ENSEMBLE_RUNS_UPDATE_REJECTED,
)

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUNS: Final = "ensemble_runs"
CANDIDATES: Final = "ensemble_candidates"
OFFER_INDEX: Final = "ix_ensemble_runs_offer_id"
RUN_INDEX: Final = "ix_ensemble_candidates_run_id"
DOWNGRADE_REFUSED: Final = (
    "ensemble_runs or ensemble_candidates holds rows: refusing to drop them in a downgrade"
)
MAX_REASON_LENGTH: Final = 600
"""The longest run reason, as the domain caps it."""
STATUSES: Final = ("ok", "degraded", "no_survivor", "judge_unavailable")
ADAPTERS: Final = ("ats", "recruiter", "balanced")
OUTCOMES: Final = ("kept", "discarded", "dropped")
SCORES: Final = (
    "keyword_recall",
    "narrative_coherence",
    "tone_alignment",
    "section_header_regularity",
)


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
        RUNS,
        ENSEMBLE_RUNS_UPDATE_REJECTED,
        ENSEMBLE_RUNS_DELETE_REJECTED,
        ENSEMBLE_RUNS_REPLACE_REJECTED,
    ),
    **_triggers(
        CANDIDATES,
        ENSEMBLE_CANDIDATES_UPDATE_REJECTED,
        ENSEMBLE_CANDIDATES_DELETE_REJECTED,
        ENSEMBLE_CANDIDATES_REPLACE_REJECTED,
    ),
}


def _within(column: str, values: Sequence[str]) -> str:
    """The check that ``column`` holds one of ``values``."""
    allowed = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({allowed})"


def _score_check(column: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        f"{column} IS NULL OR {column} BETWEEN 0 AND 100", name=f"ck_ensemble_candidates_{column}"
    )


def upgrade() -> None:
    """Create both tables, their indexes and their append-only triggers."""
    op.create_table(
        RUNS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("config_version", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("winner", sa.Text(), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("judge_failure", sa.Text(), nullable=True),
        sa.Column("judge_duration_ms", sa.Integer(), nullable=False),
        sa.Column("judge_order", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.CheckConstraint(_within("status", STATUSES), name="ck_ensemble_runs_status"),
        sa.CheckConstraint(
            f"winner IS NULL OR {_within('winner', ADAPTERS)}", name="ck_ensemble_runs_winner"
        ),
        sa.CheckConstraint(
            "(winner IS NULL) = (rationale IS NULL)", name="ck_ensemble_runs_rationale"
        ),
        sa.CheckConstraint("judge_duration_ms >= 0", name="ck_ensemble_runs_judge_duration"),
        sa.CheckConstraint(
            f"(status = 'ok') = (reason IS NULL) AND COALESCE(length(reason), 0) <= "
            f"{MAX_REASON_LENGTH}",
            name="ck_ensemble_runs_reason",
        ),
        sa.CheckConstraint(
            "(status = 'judge_unavailable') = (judge_failure IS NOT NULL)",
            name="ck_ensemble_runs_judge_failure",
        ),
    )
    op.create_index(OFFER_INDEX, RUNS, ["offer_id", "id"])
    op.create_table(
        CANDIDATES,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("run_id", sa.Text(), sa.ForeignKey("ensemble_runs.id"), nullable=False),
        sa.Column("adapter", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("cv_document", sa.Text(), nullable=True),
        *(sa.Column(score, sa.Integer(), nullable=True) for score in SCORES),
        sa.Column("factual_preservation", sa.Text(), nullable=True),
        sa.Column("verdict", sa.Text(), nullable=True),
        sa.Column("gate_failures", sa.Text(), nullable=False),
        sa.Column("drop_reason", sa.Text(), nullable=True),
        sa.Column("missing_keywords", sa.Text(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("gate_duration_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint(_within("adapter", ADAPTERS), name="ck_ensemble_candidates_adapter"),
        sa.CheckConstraint(_within("outcome", OUTCOMES), name="ck_ensemble_candidates_outcome"),
        sa.CheckConstraint(
            "(outcome = 'kept') = (cv_document IS NOT NULL)", name="ck_ensemble_candidates_cv"
        ),
        sa.CheckConstraint(
            "(outcome = 'kept' AND COALESCE(factual_preservation = 'enforced', 0)) "
            "OR (outcome != 'kept' AND factual_preservation IS NULL)",
            name="ck_ensemble_candidates_factual",
        ),
        *(_score_check(score) for score in SCORES),
        sa.CheckConstraint(
            "duration_ms >= 0 AND gate_duration_ms >= 0", name="ck_ensemble_candidates_durations"
        ),
        sa.UniqueConstraint("run_id", "adapter", name="uq_ensemble_candidates_adapter"),
    )
    op.create_index(RUN_INDEX, CANDIDATES, ["run_id"])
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
    if _count(RUNS) or _count(CANDIDATES):
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(RUN_INDEX, table_name=CANDIDATES)
    op.drop_table(CANDIDATES)
    op.drop_index(OFFER_INDEX, table_name=RUNS)
    op.drop_table(RUNS)
