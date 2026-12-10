from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

# Use native JSONB on PostgreSQL and standard JSON on other dialects (e.g., SQLite tests)
JSONType = JSON().with_variant(JSONB(), "postgresql")
BigIntPKType = BigInteger().with_variant(Integer(), "sqlite")


class SessionModel(Base):
    """One simulated banking night, isolated by session_id."""

    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    night_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    night_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    hold_capacity_per_hour: Mapped[int] = mapped_column(Integer, nullable=False)
    gap_timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    next_expected_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=2)
    active_ruleset_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("rulesets.id", use_alter=True, name="fk_sessions_active_ruleset_id"),
        nullable=True,
    )
    default_decision: Mapped[str] = mapped_column(String(32), nullable=False)
    default_reason: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    accounts: Mapped[list["AccountModel"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    events: Mapped[list["EventModel"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    cached_responses: Mapped[list["CachedResponseModel"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    rulesets: Mapped[list["RulesetModel"]] = relationship(
        back_populates="session",
        foreign_keys="RulesetModel.session_id",
        cascade="all, delete-orphan",
    )
    holds: Mapped[list["HoldModel"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    analyst_capacities: Mapped[list["AnalystCapacityModel"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    confirmed_fraud_payees: Mapped[list["ConfirmedFraudPayeeModel"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )


class AccountModel(Base):
    """Registered Byte City Bank account (A-...) for a session.

    Accounting model (whole-number Taka, never float):
        available_balance = posted_balance - reserved_balance
    """

    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("session_id", "customer_id", name="uq_accounts_session_customer"),
    )

    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    account_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(128), nullable=False)
    opening_balance: Mapped[int] = mapped_column(BigInteger, nullable=False)
    posted_balance: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reserved_balance: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    is_frozen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    frozen_at_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    session: Mapped[SessionModel] = relationship(back_populates="accounts")

    @property
    def available_balance(self) -> int:
        return self.posted_balance - self.reserved_balance


class RulesetModel(Base):
    """Versioned ruleset activated at SESSION_START or RULES_UPDATE."""

    __tablename__ = "rulesets"
    __table_args__ = (
        UniqueConstraint("session_id", "activated_at_seq", name="uq_rulesets_session_seq"),
    )

    id: Mapped[int] = mapped_column(BigIntPKType, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    activated_at_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    version: Mapped[str] = mapped_column(String(128), nullable=False)
    default_decision: Mapped[str] = mapped_column(String(32), nullable=False)
    default_reason: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_rules: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False)
    compiled_rules: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )

    session: Mapped[SessionModel] = relationship(
        back_populates="rulesets", foreign_keys=[session_id]
    )


class EventModel(Base):
    """Processed event history for a session, indexed for feature queries."""

    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_session_account_ts", "session_id", "account_id", "ts"),
        Index("ix_events_session_customer_ts", "session_id", "customer_id", "ts"),
        Index("ix_events_session_card_ts", "session_id", "card_id", "ts"),
        Index("ix_events_session_device_ts", "session_id", "device_id", "ts"),
        Index(
            "ix_events_session_counterparty_ts",
            "session_id",
            "counterparty_account_id",
            "ts",
        ),
    )

    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    customer_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    card_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    counterparty_account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    login_success: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    memo: Mapped[str | None] = mapped_column(Text, nullable=True)
    reset_method: Mapped[str | None] = mapped_column(String(128), nullable=True)
    new_device_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    counterparty_is_new: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)

    session: Mapped[SessionModel] = relationship(back_populates="events")


class CachedResponseModel(Base):
    """Idempotency cache storing canonical request payload and exact HTTP response."""

    __tablename__ = "cached_responses"

    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    canonical_payload: Mapped[str] = mapped_column(Text, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    session: Mapped[SessionModel] = relationship(back_populates="cached_responses")


class HoldModel(Base):
    """Reserved funds for money-out events that received a final HOLD decision."""

    __tablename__ = "holds"
    __table_args__ = (
        Index("ix_holds_session_account_status", "session_id", "account_id", "status"),
    )

    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    counterparty_account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    rail: Mapped[str | None] = mapped_column(String(32), nullable=True)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="OPEN")
    resolved_by_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    session: Mapped[SessionModel] = relationship(back_populates="holds")


class AnalystCapacityModel(Base):
    """Per-session Dhaka clock hour hold capacity usage."""

    __tablename__ = "analyst_capacity"

    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    dhaka_hour_bucket: Mapped[str] = mapped_column(String(32), primary_key=True)
    used_holds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    session: Mapped[SessionModel] = relationship(back_populates="analyst_capacities")


class ConfirmedFraudPayeeModel(Base):
    """Payees confirmed as fraudsters by an ANALYST_VERDICT (FRAUD) on a TRANSFER."""

    __tablename__ = "confirmed_fraud_payees"

    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    payee_account_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    confirmed_at_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)

    session: Mapped[SessionModel] = relationship(back_populates="confirmed_fraud_payees")
