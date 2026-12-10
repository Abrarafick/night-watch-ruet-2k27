from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnknownAccountError
from app.core.time_utils import dhaka_hour_bucket
from app.models.entities import AnalystCapacityModel, HoldModel
from app.repositories.ledger_repository import LedgerRepository
from app.schemas.events import EventType, TransferRail


@dataclass(frozen=True)
class PreconditionCheck:
    """Result of Pipeline Steps 2 (frozen) and 3 (insufficient funds)."""

    declined_reason: str | None
    available_balance: int


class LedgerService:
    """Whole-number Taka banking ledger implementing Problem Statement §§10.1–10.5.

    Accounting model:
        available_balance = posted_balance - reserved_balance
    """

    def __init__(self, db_session: AsyncSession) -> None:
        self._repo = LedgerRepository(db_session)

    async def credit_money_in(
        self,
        *,
        session_id: str,
        account_id: str,
        amount: int,
    ) -> int:
        """Credit SALARY_CREDIT or REMITTANCE_IN (allowed even on frozen accounts)."""
        account = await self._repo.get_account(session_id, account_id, for_update=True)
        if account is None:
            raise UnknownAccountError(f"Unknown account: {account_id}")
        account.posted_balance += amount
        return account.available_balance

    async def check_money_out_preconditions(
        self,
        *,
        session_id: str,
        account_id: str,
        amount: int,
    ) -> PreconditionCheck:
        """Evaluate Pipeline Steps 2 (frozen) and 3 (insufficient funds)."""
        account = await self._repo.get_account(session_id, account_id, for_update=True)
        if account is None:
            raise UnknownAccountError(f"Unknown account: {account_id}")

        if account.is_frozen:
            return PreconditionCheck(
                declined_reason="ACCOUNT_FROZEN",
                available_balance=account.available_balance,
            )

        if account.available_balance < amount:
            return PreconditionCheck(
                declined_reason="INSUFFICIENT_FUNDS",
                available_balance=account.available_balance,
            )

        return PreconditionCheck(
            declined_reason=None,
            available_balance=account.available_balance,
        )

    async def try_consume_hold_capacity(
        self,
        *,
        session_id: str,
        event_ts: datetime,
        hold_capacity_per_hour: int,
    ) -> bool:
        """Consume 1 analyst hold slot for the event's Dhaka clock hour if available.

        Returns True if capacity was available and consumed, False if exhausted.
        Capacity never returns when a hold is resolved.
        """
        if hold_capacity_per_hour <= 0:
            return False

        bucket = dhaka_hour_bucket(event_ts)
        row = await self._repo.get_capacity_row(session_id, bucket, for_update=True)
        if row is None:
            await self._repo.create_capacity_row(
                AnalystCapacityModel(
                    session_id=session_id,
                    dhaka_hour_bucket=bucket,
                    used_holds=1,
                )
            )
            return True

        if row.used_holds >= hold_capacity_per_hour:
            return False

        row.used_holds += 1
        return True

    async def apply_money_out_decision(
        self,
        *,
        session_id: str,
        seq: int,
        account_id: str,
        amount: int,
        decision: str,
        rail: str | None = None,
        counterparty_account_id: str | None = None,
        freeze: bool = False,
    ) -> int:
        """Atomically apply APPROVE, HOLD, or DECLINE (+ optional FREEZE) and return balance_after."""
        is_internal = rail == TransferRail.INTERNAL.value and counterparty_account_id is not None
        acct_ids = [account_id]
        if is_internal and counterparty_account_id is not None:
            acct_ids.append(counterparty_account_id)

        accounts = await self._repo.get_accounts_for_update(session_id, acct_ids)
        source = accounts.get(account_id)
        if source is None:
            raise UnknownAccountError(f"Unknown account: {account_id}")

        if decision == "APPROVE":
            source.posted_balance -= amount
            if is_internal and counterparty_account_id is not None:
                dest = accounts.get(counterparty_account_id)
                if dest is None:
                    raise UnknownAccountError(
                        f"Unknown INTERNAL counterparty account: {counterparty_account_id}"
                    )
                dest.posted_balance += amount

        elif decision == "HOLD":
            source.reserved_balance += amount
            await self._repo.create_hold(
                HoldModel(
                    session_id=session_id,
                    seq=seq,
                    account_id=account_id,
                    counterparty_account_id=counterparty_account_id,
                    rail=rail,
                    amount=amount,
                    status="OPEN",
                )
            )

        elif decision == "DECLINE":
            if freeze and not source.is_frozen:
                source.is_frozen = True
                source.frozen_at_seq = seq

        return source.available_balance

    async def apply_analyst_verdict(
        self,
        *,
        session_id: str,
        verdict_seq: int,
        ref_seq: int,
        verdict: str,
    ) -> None:
        """Apply ANALYST_VERDICT (FRAUD or LEGIT) per Problem Statement §10.4.

        1. If ref_seq has an OPEN hold:
           - FRAUD releases reserved_balance back to sender.
           - LEGIT captures reserved_balance -> posted_balance debit, and credits
             destination account on INTERNAL transfers.
        2. If verdict is FRAUD and ref_seq is a processed TRANSFER (regardless of
           original decision): permanently marks counterparty.account_id as confirmed fraud.
        """
        hold = await self._repo.get_hold(session_id, ref_seq, for_update=True)
        if hold is not None and hold.status == "OPEN":
            is_internal = (
                hold.rail == TransferRail.INTERNAL.value
                and hold.counterparty_account_id is not None
            )
            acct_ids = [hold.account_id]
            if is_internal and hold.counterparty_account_id is not None:
                acct_ids.append(hold.counterparty_account_id)

            accounts = await self._repo.get_accounts_for_update(session_id, acct_ids)
            source = accounts[hold.account_id]

            if verdict == "FRAUD":
                source.reserved_balance -= hold.amount
                hold.status = "RELEASED"
                hold.resolved_by_seq = verdict_seq
            elif verdict == "LEGIT":
                source.reserved_balance -= hold.amount
                source.posted_balance -= hold.amount
                if is_internal and hold.counterparty_account_id is not None:
                    dest = accounts[hold.counterparty_account_id]
                    dest.posted_balance += hold.amount
                hold.status = "CAPTURED"
                hold.resolved_by_seq = verdict_seq

        if verdict == "FRAUD":
            ref_event = await self._repo.get_event_by_seq(session_id, ref_seq)
            if (
                ref_event is not None
                and ref_event.event_type == EventType.TRANSFER.value
                and ref_event.counterparty_account_id is not None
            ):
                await self._repo.add_confirmed_fraud_payee(
                    session_id=session_id,
                    payee_account_id=ref_event.counterparty_account_id,
                    confirmed_at_seq=verdict_seq,
                )

    async def is_confirmed_fraud_payee(
        self, *, session_id: str, payee_account_id: str
    ) -> bool:
        """Return True if payee_account_id has been confirmed fraudulent in this session."""
        row = await self._repo.get_confirmed_fraud_payee(session_id, payee_account_id)
        return row is not None
