"""Baseline: an empty schema. The first table, ``audit_log``, arrives in story 1.5.

Revision ID: 0001
Revises:
Create Date: 2026-09-23
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create nothing: no table exists before the story that first needs it."""


def downgrade() -> None:
    """Drop nothing: the baseline created nothing."""
