from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import ensure_utc, to_bst
from app.engine.keyword_table import (
    BUILTIN_FACTS,
    FEATURE_SPECS,
    FeatureSpec,
    FilterKind,
    GroupingKey,
)
from app.models.entities import EventModel
from app.repositories.ledger_repository import LedgerRepository
from app.schemas.events import (
    MONEY_OUT_EVENT_TYPES,
    BeneficiaryAddEvent,
    CardTxnEvent,
    DeviceChangeEvent,
    EventType,
    LoginEvent,
    MfsCashoutEvent,
    NightWatchEvent,
    PasswordResetEvent,
    TransferEvent,
)


@dataclass(frozen=True)
class _EventRecord:
    """Normalized projection of a historical or current event for fast feature computation."""

    seq: int
    event_type: str
    ts_utc: datetime
    customer_id: str | None
    account_id: str | None
    card_id: str | None
    device_id: str | None
    counterparty_account_id: str | None
    agent_id: str | None
    amount: int | None
    login_success: bool | None
    memo: str | None
    reset_method: str | None
    new_device_id: str | None
    counterparty_is_new: bool | None

    def get_key(self, key: GroupingKey) -> str | None:
        if key == "account_id":
            return self.account_id
        if key == "customer.id":
            return self.customer_id
        if key == "card_id":
            return self.card_id
        if key == "device_id":
            return self.device_id
        if key == "counterparty.account_id":
            return self.counterparty_account_id
        return None

    def get_value(self, field_name: str | None) -> Any:
        if field_name == "amount":
            return self.amount
        if field_name == "agent_id":
            return self.agent_id
        if field_name == "account_id":
            return self.account_id
        if field_name == "customer.id":
            return self.customer_id
        if field_name == "device_id":
            return self.device_id
        if field_name == "memo":
            return self.memo
        if field_name == "method":
            return self.reset_method
        if field_name == "new_device_id":
            return self.new_device_id
        return None

    def matches_filter(self, filter_kind: FilterKind) -> bool:
        if filter_kind == "none":
            return True
        if filter_kind == "amount_gte_10000":
            return self.amount is not None and self.amount >= 10000
        if filter_kind == "amount_lte_100":
            return self.amount is not None and self.amount <= 100
        if filter_kind == "login_failed":
            return self.login_success is False
        if filter_kind == "login_succeeded":
            return self.login_success is True
        if filter_kind == "counterparty_is_new":
            return self.counterparty_is_new is True
        return False


def _from_event_model(row: EventModel) -> _EventRecord:
    return _EventRecord(
        seq=row.seq,
        event_type=row.event_type,
        ts_utc=ensure_utc(row.ts),
        customer_id=row.customer_id,
        account_id=row.account_id,
        card_id=row.card_id,
        device_id=row.device_id,
        counterparty_account_id=row.counterparty_account_id,
        agent_id=row.agent_id,
        amount=row.amount,
        login_success=row.login_success,
        memo=row.memo,
        reset_method=row.reset_method,
        new_device_id=row.new_device_id,
        counterparty_is_new=row.counterparty_is_new,
    )


def _from_current_event(event: NightWatchEvent) -> _EventRecord:
    customer = getattr(event, "customer", None)
    cp_account_id: str | None = None
    cp_is_new: bool | None = None
    if isinstance(event, TransferEvent):
        cp_account_id = event.counterparty.account_id
        cp_is_new = event.counterparty.first_seen is None
    elif isinstance(event, BeneficiaryAddEvent):
        cp_account_id = event.beneficiary.account_id

    return _EventRecord(
        seq=event.seq,
        event_type=event.type,
        ts_utc=ensure_utc(event.ts_dt),
        customer_id=customer.id if customer is not None else None,
        account_id=getattr(event, "account_id", None),
        card_id=event.card_id if isinstance(event, CardTxnEvent) else None,
        device_id=getattr(event, "device_id", None),
        counterparty_account_id=cp_account_id,
        agent_id=event.agent_id if isinstance(event, MfsCashoutEvent) else None,
        amount=getattr(event, "amount", None),
        login_success=event.success if isinstance(event, LoginEvent) else None,
        memo=getattr(event, "memo", None),
        reset_method=event.method if isinstance(event, PasswordResetEvent) else None,
        new_device_id=event.new_device_id if isinstance(event, DeviceChangeEvent) else None,
        counterparty_is_new=cp_is_new,
    )


class FeatureEngine:
    """Computes all 8 built-in facts and all 49 official historical f.* features."""

    def __init__(self, db_session: AsyncSession) -> None:
        self._db = db_session
        self._ledger_repo = LedgerRepository(db_session)

    async def compute_facts(
        self,
        *,
        session_id: str,
        event: NightWatchEvent,
        account_balance_before: int | None,
        requested_facts: list[str],
    ) -> dict[str, Any]:
        """Compute only the official built-in facts and f.* features in requested_facts."""
        if not requested_facts:
            return {}

        need_history = any(
            name in FEATURE_SPECS or name == "counterparty.mins_since_beneficiary_add"
            for name in requested_facts
        )
        history: list[_EventRecord] = []
        if need_history:
            stmt = (
                select(EventModel)
                .where(
                    EventModel.session_id == session_id,
                    EventModel.seq < event.seq,
                )
                .order_by(EventModel.seq.asc())
            )
            rows = (await self._db.execute(stmt)).scalars().all()
            history = [_from_event_model(r) for r in rows]

        current_rec = _from_current_event(event)
        results: dict[str, Any] = {}

        for name in requested_facts:
            if name in BUILTIN_FACTS:
                results[name] = await self._compute_builtin(
                    name=name,
                    session_id=session_id,
                    event=event,
                    account_balance_before=account_balance_before,
                    history=history,
                )
            elif name in FEATURE_SPECS:
                results[name] = self._compute_feature(
                    spec=FEATURE_SPECS[name],
                    current=current_rec,
                    history=history,
                )

        return results

    async def _compute_builtin(
        self,
        *,
        name: str,
        session_id: str,
        event: NightWatchEvent,
        account_balance_before: int | None,
        history: list[_EventRecord],
    ) -> Any:
        is_money_out = event.type in MONEY_OUT_EVENT_TYPES

        if name == "account.balance":
            return account_balance_before if is_money_out else None

        if name == "txn.hour":
            if not is_money_out:
                return None
            return to_bst(event.ts_dt).hour

        if name == "txn.geo_is_home":
            if not is_money_out:
                return None
            geo = getattr(event, "geo", None)
            customer = getattr(event, "customer", None)
            if geo is None or customer is None:
                return None
            return geo == customer.home_geo

        if name == "txn.amount_pct_of_monthly_avg":
            if not is_money_out:
                return None
            amount: int = getattr(event, "amount")
            avg_monthly_out: int = getattr(event, "customer").avg_monthly_out
            # Exact integer floor division: floor(amount * 100 / max(1, avg_monthly_out))
            return (amount * 100) // max(1, avg_monthly_out)

        # Transfer-only built-in facts
        if not isinstance(event, TransferEvent):
            return None

        if name == "counterparty.is_new":
            return event.counterparty.first_seen is None

        if name == "counterparty.first_seen_days":
            first_seen_date = event.counterparty.first_seen_date
            if first_seen_date is None:
                return None
            event_dhaka_date = to_bst(event.ts_dt).date()
            return (event_dhaka_date - first_seen_date).days

        if name == "counterparty.confirmed_fraud":
            row = await self._ledger_repo.get_confirmed_fraud_payee(
                session_id, event.counterparty.account_id
            )
            return row is not None

        if name == "counterparty.mins_since_beneficiary_add":
            customer_id = event.customer.id
            cp_id = event.counterparty.account_id
            current_ts = ensure_utc(event.ts_dt)
            latest_ts: datetime | None = None
            for past in history:
                if (
                    past.event_type == EventType.BENEFICIARY_ADD.value
                    and past.customer_id == customer_id
                    and past.counterparty_account_id == cp_id
                ):
                    latest_ts = past.ts_utc
            if latest_ts is None:
                return None
            return int((current_ts - latest_ts).total_seconds()) // 60

        return None

    @staticmethod
    def _compute_feature(
        *,
        spec: FeatureSpec,
        current: _EventRecord,
        history: list[_EventRecord],
    ) -> Any:
        # Rule Language §1.6 item 3: missing key on current event -> feature is missing (None)
        current_key_val = current.get_key(spec.key)
        if current_key_val is None:
            return None

        lower_bound: datetime | None = (
            current.ts_utc - timedelta(minutes=spec.window_minutes)
            if spec.window_minutes is not None
            else None
        )
        upper_bound = current.ts_utc

        def _qualifies(rec: _EventRecord) -> bool:
            if rec.event_type not in spec.event_types:
                return False
            if rec.get_key(spec.key) != current_key_val:
                return False
            if not rec.matches_filter(spec.filter_kind):
                return False
            if lower_bound is not None:
                if rec.ts_utc < lower_bound or rec.ts_utc > upper_bound:
                    return False
            return True

        matched = [rec for rec in history if _qualifies(rec)]
        if spec.includes_current and _qualifies(current):
            matched.append(current)

        if not matched:
            return spec.empty_default

        if spec.agg == "count":
            return len(matched)

        if spec.agg == "sum":
            total = 0
            for rec in matched:
                val = rec.get_value(spec.value_field)
                if isinstance(val, int) and not isinstance(val, bool):
                    total += val
            return total

        if spec.agg == "max":
            values = [
                val
                for rec in matched
                if isinstance((val := rec.get_value(spec.value_field)), int)
                and not isinstance(val, bool)
            ]
            return max(values) if values else spec.empty_default

        if spec.agg == "distinct":
            distinct_vals: set[tuple[type, Any]] = set()
            for rec in matched:
                val = rec.get_value(spec.value_field)
                if val is not None:
                    distinct_vals.add((type(val), val))
            return len(distinct_vals)

        if spec.agg == "latest":
            # matched is in ascending seq order; latest earlier event is matched[-1]
            latest_val = matched[-1].get_value(spec.value_field)
            return latest_val if latest_val is not None else spec.empty_default

        if spec.agg == "mins_since":
            latest_ts = matched[-1].ts_utc
            return int((current.ts_utc - latest_ts).total_seconds()) // 60

        return spec.empty_default
