"""Frozen application packages: ``package_snapshots`` (story 3.10A, AD-28).

One row per package version of an Application: ``id`` (UUIDv7), ``application_id`` (references
``applications``), ``offer_id`` (references ``offers``), ``package_version`` (from 1; unique per
Application), ``created_at``, ``adaptation_run_key``, ``answers_run_key`` (``NULL`` without a
draft), ``target_language``, ``cv_document``, ``answers`` and ``field_list`` (JSON), ``block``
(the copied text), and each file's host path and hash (``docx_host_path``, ``docx_hash``,
``pdf_host_path``, ``pdf_hash``). Triggers make it append-only against data changes (DML):
``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing
id or an existing version of the Application, so ``INSERT OR REPLACE`` cannot overwrite a row.
Another ``BEFORE INSERT`` trigger aborts a row whose ``offer_id`` is not its Application's own.
The abort messages are shared with the engine, which maps exactly these onto
``PackageSnapshotsAppendOnlyViolation``.

``downgrade`` refuses while the table holds a row.

Revision ID: 0021
Revises: 0020
Create Date: 2026-09-30
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    PACKAGE_SNAPSHOTS_DELETE_REJECTED,
    PACKAGE_SNAPSHOTS_OFFER_REJECTED,
    PACKAGE_SNAPSHOTS_REPLACE_REJECTED,
    PACKAGE_SNAPSHOTS_UPDATE_REJECTED,
)

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SNAPSHOTS: Final = "package_snapshots"
OFFER_INDEX: Final = "ix_package_snapshots_offer_id"
VERSION_INDEX: Final = "ux_package_snapshots_version"
DOWNGRADE_REFUSED: Final = "package_snapshots holds rows: refusing to drop them in a downgrade"
TRIGGERS: Final = {
    "package_snapshots_no_update": (
        "CREATE TRIGGER package_snapshots_no_update BEFORE UPDATE ON package_snapshots "
        f"BEGIN SELECT RAISE(ABORT, '{PACKAGE_SNAPSHOTS_UPDATE_REJECTED}'); END"
    ),
    "package_snapshots_no_delete": (
        "CREATE TRIGGER package_snapshots_no_delete BEFORE DELETE ON package_snapshots "
        f"BEGIN SELECT RAISE(ABORT, '{PACKAGE_SNAPSHOTS_DELETE_REJECTED}'); END"
    ),
    "package_snapshots_no_replace": (
        "CREATE TRIGGER package_snapshots_no_replace BEFORE INSERT ON package_snapshots "
        "WHEN EXISTS (SELECT 1 FROM package_snapshots WHERE id = NEW.id OR "
        "(application_id = NEW.application_id AND package_version = NEW.package_version)) "
        f"BEGIN SELECT RAISE(ABORT, '{PACKAGE_SNAPSHOTS_REPLACE_REJECTED}'); END"
    ),
    "package_snapshots_offer_of_application": (
        "CREATE TRIGGER package_snapshots_offer_of_application BEFORE INSERT ON package_snapshots "
        "WHEN NEW.offer_id IS NOT "
        "(SELECT offer_id FROM applications WHERE id = NEW.application_id) "
        f"BEGIN SELECT RAISE(ABORT, '{PACKAGE_SNAPSHOTS_OFFER_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create the table, its indexes and its append-only triggers."""
    op.create_table(
        SNAPSHOTS,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("application_id", sa.Text(), sa.ForeignKey("applications.id"), nullable=False),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("package_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("adaptation_run_key", sa.Text(), nullable=False),
        sa.Column("answers_run_key", sa.Text(), nullable=True),
        sa.Column("target_language", sa.Text(), nullable=False),
        sa.Column("cv_document", sa.Text(), nullable=False),
        sa.Column("answers", sa.Text(), nullable=False),
        sa.Column("field_list", sa.Text(), nullable=False),
        sa.Column("block", sa.Text(), nullable=False),
        sa.Column("docx_host_path", sa.Text(), nullable=False),
        sa.Column("docx_hash", sa.Text(), nullable=False),
        sa.Column("pdf_host_path", sa.Text(), nullable=False),
        sa.Column("pdf_hash", sa.Text(), nullable=False),
        sa.CheckConstraint("package_version >= 1", name="ck_package_snapshots_version"),
        sa.CheckConstraint("target_language IN ('en', 'fr')", name="ck_package_snapshots_language"),
    )
    op.create_index(OFFER_INDEX, SNAPSHOTS, ["offer_id"])
    op.create_index(VERSION_INDEX, SNAPSHOTS, ["application_id", "package_version"], unique=True)
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the table; refuse while it holds a row.

    Raises:
        RuntimeError: The table holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(SNAPSHOTS)))
    if stored.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(VERSION_INDEX, table_name=SNAPSHOTS)
    op.drop_index(OFFER_INDEX, table_name=SNAPSHOTS)
    op.drop_table(SNAPSHOTS)
