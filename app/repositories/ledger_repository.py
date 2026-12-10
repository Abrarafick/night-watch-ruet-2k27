from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import (
    AccountModel,
    AnalystCapacityModel,
    ConfirmedFraudPayeeModel,
    EventModel,
    HoldModel,
)


class LedgerRepository:
    """Async SQLAlchemy repository for accounts, holds, capacity, and confirmed fraud payees."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _supports_for_update(self) -> bool:
        bind = self._session.bind
        if bind is None:
            return False
        return bind.dialect.name == "postgresql"

    async def get_accounts_for_update(
        self, session_id: str, account_ids: list[str]
    ) -> dict[str, AccountModel]:
        """Fetch and lock accounts in deterministic sorted account_id order (deadlock-free)."""
        unique_sorted = sorted(set(account_ids))
        if not unique_sorted:
            return {}

        stmt = (
            select(AccountModel)
            .where(
                AccountModel.session_id == session_id,
                AccountModel.account_id.in_(unique_sorted),
            )
            .order_by(AccountModel.account_id.asc())
        )
        if self._supports_for_update():
            stmt = stmt.with_for_update()

        result = await self._session.execute(stmt)
        rows = result.scalars().all()
        return {row.account_id: row for row in rows}

    async def get_account(
        self, session_id: str, account_id: str, *, for_update: bool = False
    ) -> AccountModel | None:
        stmt = select(AccountModel).where(
            AccountModel.session_id == session_id,
            AccountModel.account_id == account_id,
        )
        if for_update and self._supports_for_update():
            stmt = stmt.with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_hold(self, hold: HoldModel) -> None:
        self._session.add(hold)
        await self._session.flush()

    async def get_hold(
        self, session_id: str, seq: int, *, for_update: bool = False
    ) -> HoldModel | None:
        stmt = select(HoldModel).where(
            HoldModel.session_id == session_id,
            HoldModel.seq == seq,
        )
        if for_update and self._supports_for_update():
            stmt = stmt.with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_event_by_seq(self, session_id: str, seq: int) -> EventModel | None:
        stmt = select(EventModel).where(
            EventModel.session_id == session_id,
            EventModel.seq == seq,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_capacity_row(
        self, session_id: str, hour_bucket: str, *, for_update: bool = False
    ) -> AnalystCapacityModel | None:
        stmt = select(AnalystCapacityModel).where(
            AnalystCapacityModel.session_id == session_id,
            AnalystCapacityModel.dhaka_hour_bucket == hour_bucket,
        )
        if for_update and self._supports_for_update():
            stmt = stmt.with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_capacity_row(self, row: AnalystCapacityModel) -> None:
        self._session.add(row)
        await self._session.flush()

    async def get_confirmed_fraud_payee(
        self, session_id: str, payee_account_id: str
    ) -> ConfirmedFraudPayeeModel | None:
        stmt = select(ConfirmedFraudPayeeModel).where(
            ConfirmedFraudPayeeModel.session_id == session_id,
            ConfirmedFraudPayeeModel.payee_account_id == payee_account_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def add_confirmed_fraud_payee(
        self, session_id: str, payee_account_id: str, confirmed_at_seq: int
    ) -> None:
        existing = await self.get_confirmed_fraud_payee(session_id, payee_account_id)
        if existing is None:
            self._session.add(
                ConfirmedFraudPayeeModel(
                    session_id=session_id,
                    payee_account_id=payee_account_id,
                    confirmed_at_seq=confirmed_at_seq,
                )
            )
            await self._session.flush()
