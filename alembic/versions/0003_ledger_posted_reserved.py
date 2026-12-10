"""Split accounts.available_balance into posted_balance and reserved_balance.

Revision ID: 0003_ledger_posted_reserved
Revises: 0002_core_night_watch_tables
Create Date: 2026-12-10 19:25:00+06:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0003_ledger_posted_reserved"
down_revision: str | Sequence[str] | None = "0002_core_night_watch_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "accounts",
        "available_balance",
        new_column_name="posted_balance",
        existing_type=sa.BigInteger(),
        existing_nullable=False,
    )
    op.add_column(
        "accounts",
        sa.Column(
            "reserved_balance",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    op.drop_column("accounts", "reserved_balance")
    op.alter_column(
        "accounts",
        "posted_balance",
        new_column_name="available_balance",
        existing_type=sa.BigInteger(),
        existing_nullable=False,
    )
