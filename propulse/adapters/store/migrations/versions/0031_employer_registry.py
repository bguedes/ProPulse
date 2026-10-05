"""The registry proposes itself: board probes, Bruno's declarations, the probe's state (8.6a).

``employer_probes``: one row per public board probed for a digest company the registry does not
declare: ``id`` (UUIDv7), ``company`` (as its digest offers spell it), ``company_key`` (its
normalised form), ``kind`` (``greenhouse``, ``lever`` or ``ashby``), ``slug``, ``outcome``
(``proposed``, ``board_without_match``, ``not_found`` or ``unreachable``), ``cause``, ``matches``
(JSON: the digest offers the board matched and the posting each matched, ``[]`` unless
``proposed``), ``run_key`` and ``probed_at``. A proposal is a ``proposed`` row.

``employer_declarations``: one row per decision of Bruno's: ``id`` (UUIDv7), ``action``
(``accepted``, ``rejected``, ``revoked`` or ``excluded``), ``provenance`` (``probe`` or
``url``), ``probe_id`` (the proposal decided; required for a ``probe`` acceptance or
rejection, and decided once: a partial unique index), ``entry_id`` (the ``accepted`` row a
revocation ends, set exactly for ``revoked``, unique among revocations, and checked by trigger
to name an ``accepted`` row), ``company`` and ``company_key``, ``name``, ``entry`` (JSON: the
registry entry; ``NULL`` exactly for ``excluded``, a company never searched again),
``evidence`` (JSON) and ``decided_at``. Accept, reject, revoke and exclude are rows, never
updates.

``probe_host_backoffs``: one row per 429 or 5xx a public ATS API host answered a probe with:
``host``, ``http_status``, ``until`` (its ``Retry-After`` honoured) and ``observed_at``.
``probe_runs``: one row per probe run, ``run_key`` and ``started_at``, so a restart does not
probe again before the interval.

Triggers make every table append-only against data changes (DML), like ``0026``: ``BEFORE
UPDATE`` and ``BEFORE INSERT`` on an existing id always abort, and so does ``BEFORE DELETE``,
with one documented retention exception: an ``employer_probes`` row that is a ``not_found`` or
an ``unreachable`` past its retry window (``PROBE_RETENTION_SQL``) may be deleted, since it
decides nothing any more. The abort messages are shared with the engine, which maps exactly
these onto ``EmployerRegistryAppendOnlyViolation``.

``downgrade`` refuses while any of the four tables holds a row.

Revision ID: 0031
Revises: 0030
Create Date: 2026-10-04
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    EMPLOYER_DECLARATIONS_DELETE_REJECTED,
    EMPLOYER_DECLARATIONS_ENTRY_REJECTED,
    EMPLOYER_DECLARATIONS_REPLACE_REJECTED,
    EMPLOYER_DECLARATIONS_UPDATE_REJECTED,
    EMPLOYER_PROBES_DELETE_REJECTED,
    EMPLOYER_PROBES_REPLACE_REJECTED,
    EMPLOYER_PROBES_UPDATE_REJECTED,
    PROBE_BACKOFFS_DELETE_REJECTED,
    PROBE_BACKOFFS_REPLACE_REJECTED,
    PROBE_BACKOFFS_UPDATE_REJECTED,
    PROBE_RETENTION_SQL,
    PROBE_RUNS_DELETE_REJECTED,
    PROBE_RUNS_REPLACE_REJECTED,
    PROBE_RUNS_UPDATE_REJECTED,
)

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROBES: Final = "employer_probes"
DECLARATIONS: Final = "employer_declarations"
BACKOFFS: Final = "probe_host_backoffs"
RUNS: Final = "probe_runs"
TABLES: Final = (DECLARATIONS, PROBES, BACKOFFS, RUNS)
INDEXES: Final = {
    "ix_employer_probes_company_key_id": (PROBES, ["company_key", "id"]),
    "ix_employer_declarations_probe_id": (DECLARATIONS, ["probe_id"]),
    "ix_probe_host_backoffs_host_id": (BACKOFFS, ["host", "id"]),
}
DECIDED_ONCE: Final = "ux_employer_declarations_decided_probe"
REVOKED_ONCE: Final = "ux_employer_declarations_revoked_entry"
DOWNGRADE_REFUSED: Final = "{table} holds rows: refusing to drop it in a downgrade"
KINDS: Final = ("greenhouse", "lever", "ashby")
OUTCOMES: Final = ("proposed", "board_without_match", "not_found", "unreachable")
ACTIONS: Final = ("accepted", "rejected", "revoked", "excluded")
PROVENANCES: Final = ("probe", "url")


def _triggers(table: str, update: str, delete: str, replace: str, keep: str = "") -> dict[str, str]:
    when = f"WHEN NOT {keep} " if keep else ""
    return {
        f"{table}_no_update": (
            f"CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table} "
            f"BEGIN SELECT RAISE(ABORT, '{update}'); END"
        ),
        f"{table}_no_delete": (
            f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} {when}"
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
        PROBES,
        EMPLOYER_PROBES_UPDATE_REJECTED,
        EMPLOYER_PROBES_DELETE_REJECTED,
        EMPLOYER_PROBES_REPLACE_REJECTED,
        keep=PROBE_RETENTION_SQL.replace("outcome", "OLD.outcome").replace(
            "probed_at", "OLD.probed_at"
        ),
    ),
    **_triggers(
        DECLARATIONS,
        EMPLOYER_DECLARATIONS_UPDATE_REJECTED,
        EMPLOYER_DECLARATIONS_DELETE_REJECTED,
        EMPLOYER_DECLARATIONS_REPLACE_REJECTED,
    ),
    f"{DECLARATIONS}_revokes_accepted": (
        f"CREATE TRIGGER {DECLARATIONS}_revokes_accepted BEFORE INSERT ON {DECLARATIONS} "
        "WHEN NEW.entry_id IS NOT NULL AND NOT EXISTS "
        f"(SELECT 1 FROM {DECLARATIONS} WHERE id = NEW.entry_id AND action = 'accepted') "
        f"BEGIN SELECT RAISE(ABORT, '{EMPLOYER_DECLARATIONS_ENTRY_REJECTED}'); END"
    ),
    **_triggers(
        BACKOFFS,
        PROBE_BACKOFFS_UPDATE_REJECTED,
        PROBE_BACKOFFS_DELETE_REJECTED,
        PROBE_BACKOFFS_REPLACE_REJECTED,
    ),
    **_triggers(
        RUNS, PROBE_RUNS_UPDATE_REJECTED, PROBE_RUNS_DELETE_REJECTED, PROBE_RUNS_REPLACE_REJECTED
    ),
}


def _among(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _probes() -> None:
    op.create_table(
        PROBES,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("company_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("cause", sa.Text(), nullable=True),
        sa.Column("matches", sa.Text(), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("probed_at", sa.Text(), nullable=False),
        sa.CheckConstraint(f"kind IN ({_among(KINDS)})", name="ck_employer_probes_kind"),
        sa.CheckConstraint(f"outcome IN ({_among(OUTCOMES)})", name="ck_employer_probes_outcome"),
        sa.CheckConstraint(
            "(outcome = 'proposed') = (matches <> '[]')", name="ck_employer_probes_matches"
        ),
    )


def _declarations() -> None:
    op.create_table(
        DECLARATIONS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("provenance", sa.Text(), nullable=False),
        sa.Column("probe_id", sa.Text(), sa.ForeignKey(f"{PROBES}.id"), nullable=True),
        sa.Column("entry_id", sa.Text(), sa.ForeignKey(f"{DECLARATIONS}.id"), nullable=True),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("company_key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("entry", sa.Text(), nullable=True),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("decided_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            f"action IN ({_among(ACTIONS)})", name="ck_employer_declarations_action"
        ),
        sa.CheckConstraint(
            f"provenance IN ({_among(PROVENANCES)})", name="ck_employer_declarations_provenance"
        ),
        sa.CheckConstraint(
            "(action = 'revoked') = (entry_id IS NOT NULL)",
            name="ck_employer_declarations_entry_id",
        ),
        sa.CheckConstraint(
            "(action = 'excluded') = (entry IS NULL)", name="ck_employer_declarations_entry"
        ),
        sa.CheckConstraint(
            "NOT (provenance = 'probe' AND action IN ('accepted', 'rejected') "
            "AND probe_id IS NULL)",
            name="ck_employer_declarations_probe_id",
        ),
    )
    op.create_index(
        DECIDED_ONCE,
        DECLARATIONS,
        ["probe_id"],
        unique=True,
        sqlite_where=sa.text("action IN ('accepted', 'rejected')"),
    )
    op.create_index(
        REVOKED_ONCE,
        DECLARATIONS,
        ["entry_id"],
        unique=True,
        sqlite_where=sa.text("action = 'revoked'"),
    )


def upgrade() -> None:
    """Create the four tables, their indexes and their append-only triggers."""
    _probes()
    _declarations()
    op.create_table(
        BACKOFFS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=False),
        sa.Column("until", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "http_status = 429 OR http_status BETWEEN 500 AND 599",
            name="ck_probe_host_backoffs_status",
        ),
    )
    op.create_table(
        RUNS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("started_at", sa.Text(), nullable=False),
    )
    for name, (table, columns) in INDEXES.items():
        op.create_index(name, table, columns)
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the four tables; refuse while any holds a row.

    Raises:
        RuntimeError: A table holds at least one row; nothing was dropped.
    """
    for table in TABLES:
        stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(table)))
        if int(stored.scalar_one()):
            raise RuntimeError(DOWNGRADE_REFUSED.format(table=table))
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    for name, (table, _) in INDEXES.items():
        op.drop_index(name, table_name=table)
    op.drop_index(REVOKED_ONCE, table_name=DECLARATIONS)
    op.drop_index(DECIDED_ONCE, table_name=DECLARATIONS)
    for table in TABLES:
        op.drop_table(table)
