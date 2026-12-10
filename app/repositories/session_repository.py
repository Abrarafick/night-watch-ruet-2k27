from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import ensure_utc
from app.models.entities import (
    AccountModel,
    CachedResponseModel,
    EventModel,
    RulesetModel,
    SessionModel,
)
from app.schemas.events import (
    BeneficiaryAddEvent,
    CardTxnEvent,
    DeviceChangeEvent,
    LoginEvent,
    MfsCashoutEvent,
    NightWatchEvent,
    PasswordResetEvent,
    TransferEvent,
)


class SessionRepository:
    """Async SQLAlchemy repository for sessions, accounts, rulesets, events, and idempotency cache."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _supports_for_update(self) -> bool:
        bind = self._session.bind
        if bind is None:
            return False
        return bind.dialect.name == "postgresql"

    async def get_cached_response(
        self, session_id: str, seq: int
    ) -> CachedResponseModel | None:
        stmt = select(CachedResponseModel).where(
            CachedResponseModel.session_id == session_id,
            CachedResponseModel.seq == seq,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_session(
        self, session_id: str, *, for_update: bool = False
    ) -> SessionModel | None:
        stmt = select(SessionModel).where(SessionModel.session_id == session_id)
        if for_update and self._supports_for_update():
            stmt = stmt.with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_account_ids(self, session_id: str) -> set[str]:
        stmt = select(AccountModel.account_id).where(AccountModel.session_id == session_id)
        result = await self._session.execute(stmt)
        return set(result.scalars().all())

    async def create_session(self, session_model: SessionModel) -> None:
        self._session.add(session_model)
        await self._session.flush()

    async def add_accounts(self, accounts: list[AccountModel]) -> None:
        self._session.add_all(accounts)
        await self._session.flush()

    async def create_ruleset(self, ruleset: RulesetModel) -> RulesetModel:
        self._session.add(ruleset)
        await self._session.flush()
        return ruleset

    async def record_event(
        self,
        event: NightWatchEvent,
        raw_payload: dict[str, Any],
        decision: str | None,
    ) -> EventModel:
        customer = getattr(event, "customer", None)
        customer_id = customer.id if customer is not None else None
        account_id = getattr(event, "account_id", None)
        card_id = event.card_id if isinstance(event, CardTxnEvent) else None
        device_id = getattr(event, "device_id", None)

        counterparty_account_id: str | None = None
        counterparty_is_new: bool | None = None
        if isinstance(event, TransferEvent):
            counterparty_account_id = event.counterparty.account_id
            counterparty_is_new = event.counterparty.first_seen is None
        elif isinstance(event, BeneficiaryAddEvent):
            counterparty_account_id = event.beneficiary.account_id

        agent_id = event.agent_id if isinstance(event, MfsCashoutEvent) else None
        amount = getattr(event, "amount", None)
        login_success = event.success if isinstance(event, LoginEvent) else None
        memo = getattr(event, "memo", None)
        reset_method = event.method if isinstance(event, PasswordResetEvent) else None
        new_device_id = event.new_device_id if isinstance(event, DeviceChangeEvent) else None

        model = EventModel(
            session_id=event.session_id,
            seq=event.seq,
            event_type=event.type,
            ts=ensure_utc(event.ts_dt),
            customer_id=customer_id,
            account_id=account_id,
            card_id=card_id,
            device_id=device_id,
            counterparty_account_id=counterparty_account_id,
            agent_id=agent_id,
            amount=amount,
            login_success=login_success,
            memo=memo,
            reset_method=reset_method,
            new_device_id=new_device_id,
            counterparty_is_new=counterparty_is_new,
            decision=decision,
            raw_payload=raw_payload,
        )
        self._session.add(model)
        await self._session.flush()
        return model

    async def save_cached_response(
        self,
        *,
        session_id: str,
        seq: int,
        canonical_payload: str,
        payload_hash: str,
        http_status: int,
        response_body: dict[str, Any],
    ) -> CachedResponseModel:
        model = CachedResponseModel(
            session_id=session_id,
            seq=seq,
            canonical_payload=canonical_payload,
            payload_hash=payload_hash,
            http_status=http_status,
            response_body=response_body,
        )
        self._session.add(model)
        await self._session.flush()
        return model
