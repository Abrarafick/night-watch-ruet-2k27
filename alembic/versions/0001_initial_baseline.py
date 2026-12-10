"""Initial baseline migration.

Revision ID: 0001_initial_baseline
Revises:
Create Date: 2026-12-10 19:00:00+06:00
"""

from collections.abc import Sequence

revision: str = "0001_initial_baseline"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Baseline revision establishing Alembic version tracking."""
    pass


def downgrade() -> None:
    """Revert baseline revision."""
    pass
