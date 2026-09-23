"""The imported inputs: ``input_versions`` and ``claim_requirements`` (story 1.8).

``input_versions`` holds one row per confirmed CV import: ``version`` (unique, from 1,
monotonic), ``imported_at``, ``source_hash``, and the ``cv_document``, ``claim_set``,
``profile`` and ``voice_samples`` as JSON text. The whole database is encrypted, so these are
encrypted at rest like everything else.

Triggers make ``input_versions`` append-only against data changes (DML):

- ``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort;
- ``BEFORE INSERT`` aborts when the id or the version already exists, so ``INSERT OR REPLACE``
  cannot overwrite a version behind the delete trigger's back.

``claim_requirements`` is human intent (AD-23): the ``required`` flag Bruno sets on a claim,
keyed by the claim's fingerprint so the flag carries across versions. It is updated in place.

The abort messages are shared with the engine, which maps exactly these onto
``InputsAppendOnlyViolation`` (see ``propulse.adapters.store.append_only``).

Revision ID: 0004
Revises: 0003
Create Date: 2026-09-23
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    INPUTS_DELETE_REJECTED,
    INPUTS_REPLACE_REJECTED,
    INPUTS_UPDATE_REJECTED,
)

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VERSIONS_TABLE: Final = "input_versions"
REQUIREMENTS_TABLE: Final = "claim_requirements"
DOWNGRADE_REFUSED: Final = (
    "input_versions holds imported CV versions: refusing to drop it in a downgrade"
)
TRIGGERS: Final = {
    "input_versions_no_update": (
        "CREATE TRIGGER input_versions_no_update BEFORE UPDATE ON input_versions "
        f"BEGIN SELECT RAISE(ABORT, '{INPUTS_UPDATE_REJECTED}'); END"
    ),
    "input_versions_no_delete": (
        "CREATE TRIGGER input_versions_no_delete BEFORE DELETE ON input_versions "
        f"BEGIN SELECT RAISE(ABORT, '{INPUTS_DELETE_REJECTED}'); END"
    ),
    "input_versions_no_replace": (
        "CREATE TRIGGER input_versions_no_replace BEFORE INSERT ON input_versions "
        "WHEN EXISTS (SELECT 1 FROM input_versions WHERE id = NEW.id OR version = NEW.version) "
        f"BEGIN SELECT RAISE(ABORT, '{INPUTS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create both tables and the append-only triggers of ``input_versions``."""
    op.create_table(
        VERSIONS_TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, unique=True),
        sa.Column("imported_at", sa.Text(), nullable=False),
        sa.Column("source_hash", sa.Text(), nullable=False),
        sa.Column("cv_document", sa.Text(), nullable=False),
        sa.Column("claim_set", sa.Text(), nullable=False),
        sa.Column("profile", sa.Text(), nullable=False),
        sa.Column("voice_samples", sa.Text(), nullable=False),
        sa.CheckConstraint("version > 0", name="ck_input_versions_version"),
    )
    for statement in TRIGGERS.values():
        op.execute(statement)
    op.create_table(
        REQUIREMENTS_TABLE,
        sa.Column("fingerprint", sa.Text(), primary_key=True),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    """Drop both tables; refuse while any version exists.

    Raises:
        RuntimeError: ``input_versions`` holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(VERSIONS_TABLE)))
    if stored.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_table(REQUIREMENTS_TABLE)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_table(VERSIONS_TABLE)
