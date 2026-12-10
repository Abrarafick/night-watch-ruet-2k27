"""Create core Night Watch tables for sessions, accounts, events, idempotency, rulesets, holds, capacity, and fraud payees.

Revision ID: 0002_core_night_watch_tables
Revises: 0001_initial_baseline
Create Date: 2026-12-10 19:10:00+06:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_core_night_watch_tables"
down_revision: str | Sequence[str] | None = "0001_initial_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("night_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("night_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hold_capacity_per_hour", sa.Integer(), nullable=False),
        sa.Column("gap_timeout_ms", sa.Integer(), nullable=False),
        sa.Column("next_expected_seq", sa.BigInteger(), nullable=False, server_default="2"),
        sa.Column("active_ruleset_id", sa.BigInteger(), nullable=True),
        sa.Column("default_decision", sa.String(length=32), nullable=False),
        sa.Column("default_reason", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("session_id"),
    )

    op.create_table(
        "rulesets",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("activated_at_seq", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.String(length=128), nullable=False),
        sa.Column("default_decision", sa.String(length=32), nullable=False),
        sa.Column("default_reason", sa.String(length=64), nullable=False),
        sa.Column("raw_rules", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("compiled_rules", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "activated_at_seq", name="uq_rulesets_session_seq"),
    )
    op.create_index("ix_rulesets_session_id", "rulesets", ["session_id"], unique=False)

    op.create_foreign_key(
        "fk_sessions_active_ruleset_id",
        "sessions",
        "rulesets",
        ["active_ruleset_id"],
        ["id"],
    )

    op.create_table(
        "accounts",
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("account_id", sa.String(length=128), nullable=False),
        sa.Column("customer_id", sa.String(length=128), nullable=False),
        sa.Column("opening_balance", sa.BigInteger(), nullable=False),
        sa.Column("available_balance", sa.BigInteger(), nullable=False),
        sa.Column("is_frozen", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("frozen_at_seq", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "account_id"),
        sa.UniqueConstraint("session_id", "customer_id", name="uq_accounts_session_customer"),
    )

    op.create_table(
        "events",
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("customer_id", sa.String(length=128), nullable=True),
        sa.Column("account_id", sa.String(length=128), nullable=True),
        sa.Column("card_id", sa.String(length=128), nullable=True),
        sa.Column("device_id", sa.String(length=128), nullable=True),
        sa.Column("counterparty_account_id", sa.String(length=128), nullable=True),
        sa.Column("agent_id", sa.String(length=128), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=True),
        sa.Column("login_success", sa.Boolean(), nullable=True),
        sa.Column("memo", sa.Text(), nullable=True),
        sa.Column("reset_method", sa.String(length=128), nullable=True),
        sa.Column("new_device_id", sa.String(length=128), nullable=True),
        sa.Column("counterparty_is_new", sa.Boolean(), nullable=True),
        sa.Column("decision", sa.String(length=32), nullable=True),
        sa.Column("raw_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "seq"),
    )
    op.create_index("ix_events_session_account_ts", "events", ["session_id", "account_id", "ts"])
    op.create_index("ix_events_session_customer_ts", "events", ["session_id", "customer_id", "ts"])
    op.create_index("ix_events_session_card_ts", "events", ["session_id", "card_id", "ts"])
    op.create_index("ix_events_session_device_ts", "events", ["session_id", "device_id", "ts"])
    op.create_index(
        "ix_events_session_counterparty_ts",
        "events",
        ["session_id", "counterparty_account_id", "ts"],
    )

    op.create_table(
        "cached_responses",
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("canonical_payload", sa.Text(), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=False),
        sa.Column("response_body", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "seq"),
    )

    op.create_table(
        "holds",
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.String(length=128), nullable=False),
        sa.Column("counterparty_account_id", sa.String(length=128), nullable=True),
        sa.Column("rail", sa.String(length=32), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="OPEN"),
        sa.Column("resolved_by_seq", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "seq"),
    )
    op.create_index("ix_holds_session_account_status", "holds", ["session_id", "account_id", "status"])

    op.create_table(
        "analyst_capacity",
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("dhaka_hour_bucket", sa.String(length=32), nullable=False),
        sa.Column("used_holds", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "dhaka_hour_bucket"),
    )

    op.create_table(
        "confirmed_fraud_payees",
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("payee_account_id", sa.String(length=128), nullable=False),
        sa.Column("confirmed_at_seq", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "payee_account_id"),
    )


def downgrade() -> None:
    op.drop_table("confirmed_fraud_payees")
    op.drop_table("analyst_capacity")
    op.drop_index("ix_holds_session_account_status", table_name="holds")
    op.drop_table("holds")
    op.drop_table("cached_responses")
    op.drop_index("ix_events_session_counterparty_ts", table_name="events")
    op.drop_index("ix_events_session_device_ts", table_name="events")
    op.drop_index("ix_events_session_card_ts", table_name="events")
    op.drop_index("ix_events_session_customer_ts", table_name="events")
    op.drop_index("ix_events_session_account_ts", table_name="events")
    op.drop_table("events")
    op.drop_table("accounts")
    op.drop_constraint("fk_sessions_active_ruleset_id", "sessions", type_="foreignkey")
    op.drop_index("ix_rulesets_session_id", table_name="rulesets")
    op.drop_table("rulesets")
    op.drop_table("sessions")
