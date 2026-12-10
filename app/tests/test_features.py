from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.time_utils import BST_OFFSET, ensure_utc
from app.engine.feature_engine import FeatureEngine
from app.engine.keyword_table import (
    BUILTIN_FACTS,
    FEATURE_SPECS,
    extract_response_facts_for_rules,
)
from app.models import Base, ConfirmedFraudPayeeModel, EventModel, SessionModel
from app.schemas.events import (
    BillPayEvent,
    CardTxnEvent,
    MfsCashoutEvent,
    TransferEvent,
)


def _ts_str(dt_bst: datetime) -> str:
    return dt_bst.astimezone(BST_OFFSET).strftime("%Y-%m-%dT%H:%M:%S+06:00")


def _cust(cid: str = "C-1", *, avg_monthly_out: int = 30000, home_geo: str = "Rajshahi") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 1,
        "avg_monthly_out": avg_monthly_out,
        "home_geo": home_geo,
    }


@pytest.fixture
async def feat_db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "features_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_conn: Any, _record: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _seed_session(db: AsyncSession, session_id: str) -> None:
    t0 = datetime(2026, 12, 10, 22, 0, 0, tzinfo=BST_OFFSET)
    db.add(
        SessionModel(
            session_id=session_id,
            night_start=ensure_utc(t0),
            night_end=ensure_utc(t0 + timedelta(hours=6)),
            hold_capacity_per_hour=5,
            gap_timeout_ms=1500,
            next_expected_seq=2,
            default_decision="APPROVE",
            default_reason="NONE",
        )
    )
    await db.flush()


async def _add_hist_event(
    db: AsyncSession,
    *,
    session_id: str,
    seq: int,
    event_type: str,
    ts_bst: datetime,
    customer_id: str | None = "C-1",
    account_id: str | None = "A-1",
    card_id: str | None = None,
    device_id: str | None = "D-1",
    counterparty_account_id: str | None = None,
    agent_id: str | None = None,
    amount: int | None = None,
    login_success: bool | None = None,
    memo: str | None = None,
    reset_method: str | None = None,
    new_device_id: str | None = None,
    counterparty_is_new: bool | None = None,
    decision: str = "ACK",
) -> None:
    db.add(
        EventModel(
            session_id=session_id,
            seq=seq,
            event_type=event_type,
            ts=ensure_utc(ts_bst),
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
            raw_payload={"seq": seq, "type": event_type},
        )
    )
    await db.flush()


def test_catalog_completeness_counts() -> None:
    assert len(BUILTIN_FACTS) == 8
    assert len(FEATURE_SPECS) == 49


def test_extract_response_facts_filters_disabled_event_and_unknown_facts() -> None:
    rules = [
        {
            "id": "R-1",
            "enabled": True,
            "when": {
                "all": [
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "counterparty.is_new", "op": "eq", "value": True},
                    {"fact": "unknown.risk_score", "op": "gt", "value": 80},
                ]
            },
        },
        {
            "id": "R-2",
            "enabled": False,
            "when": {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
        },
        {
            "id": "R-3",
            "enabled": True,
            "when": {"not": {"fact": "f.out_count_10m", "op": "eq", "value": 0}},
        },
    ]
    extracted = extract_response_facts_for_rules(rules)
    assert extracted == ["f.mins_since_sim_swap", "counterparty.is_new", "f.out_count_10m"]


@pytest.mark.asyncio
async def test_all_8_builtin_facts_exact_semantics(
    feat_db: async_sessionmaker[AsyncSession],
) -> None:
    async with feat_db() as db:
        await _seed_session(db, "S-BI")
        now_bst = datetime(2026, 12, 11, 0, 15, 59, tzinfo=BST_OFFSET)  # Dhaka hour 0

        # Beneficiary added 10m 59s earlier -> floored whole minutes = 10
        await _add_hist_event(
            db,
            session_id="S-BI",
            seq=2,
            event_type="BENEFICIARY_ADD",
            ts_bst=now_bst - timedelta(minutes=10, seconds=59),
            customer_id="C-1",
            account_id=None,
            counterparty_account_id="X-500",
        )
        db.add(
            ConfirmedFraudPayeeModel(
                session_id="S-BI",
                payee_account_id="X-500",
                confirmed_at_seq=3,
            )
        )
        await db.commit()

        transfer = TransferEvent.model_validate(
            {
                "session_id": "S-BI",
                "seq": 4,
                "type": "TRANSFER",
                "ts": _ts_str(now_bst),
                "received_at": _ts_str(now_bst),
                "customer": _cust("C-1", avg_monthly_out=30000, home_geo="Rajshahi"),
                "account_id": "A-1",
                "amount": 10000,  # floor(10000 * 100 / 30000) = 33
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "X-500",
                    "bank": "Bank",
                    "name": "Payee",
                    "first_seen": "2026-12-01",  # 10 calendar days before 2026-12-11 in Dhaka
                },
            }
        )

        engine = FeatureEngine(db)
        facts = await engine.compute_facts(
            session_id="S-BI",
            event=transfer,
            account_balance_before=80000,
            requested_facts=sorted(BUILTIN_FACTS),
        )
        assert facts == {
            "account.balance": 80000,
            "counterparty.confirmed_fraud": True,
            "counterparty.first_seen_days": 10,
            "counterparty.is_new": False,
            "counterparty.mins_since_beneficiary_add": 10,
            "txn.amount_pct_of_monthly_avg": 33,
            "txn.geo_is_home": False,
            "txn.hour": 0,
        }

        # Non-transfer (BILL_PAY) lacks geo and counterparty facts; avg_monthly_out=0 uses max(1, 0)
        bill = BillPayEvent.model_validate(
            {
                "session_id": "S-BI",
                "seq": 5,
                "type": "BILL_PAY",
                "ts": _ts_str(now_bst),
                "received_at": _ts_str(now_bst),
                "customer": _cust("C-1", avg_monthly_out=0, home_geo="Rajshahi"),
                "account_id": "A-1",
                "amount": 250,
                "biller_category": "ELECTRICITY",
            }
        )
        bill_facts = await engine.compute_facts(
            session_id="S-BI",
            event=bill,
            account_balance_before=50000,
            requested_facts=sorted(BUILTIN_FACTS),
        )
        assert bill_facts["account.balance"] == 50000
        assert bill_facts["txn.hour"] == 0
        assert bill_facts["txn.amount_pct_of_monthly_avg"] == 25000
        assert bill_facts["txn.geo_is_home"] is None
        assert bill_facts["counterparty.is_new"] is None
        assert bill_facts["counterparty.first_seen_days"] is None
        assert bill_facts["counterparty.confirmed_fraud"] is None
        assert bill_facts["counterparty.mins_since_beneficiary_add"] is None


@pytest.mark.asyncio
async def test_window_boundaries_exact_inclusive_and_1s_outside(
    feat_db: async_sessionmaker[AsyncSession],
) -> None:
    async with feat_db() as db:
        await _seed_session(db, "S-WIN")
        t_now = datetime(2026, 12, 10, 23, 30, 0, tzinfo=BST_OFFSET)

        # 1 second OUTSIDE 10m window -> excluded
        await _add_hist_event(
            db,
            session_id="S-WIN",
            seq=2,
            event_type="TRANSFER",
            ts_bst=t_now - timedelta(minutes=10, seconds=1),
            account_id="A-1",
            amount=1000,
            decision="DECLINE",
        )
        # EXACT lower boundary (t - 10m) -> included (even though decision was DECLINE!)
        await _add_hist_event(
            db,
            session_id="S-WIN",
            seq=3,
            event_type="BILL_PAY",
            ts_bst=t_now - timedelta(minutes=10),
            account_id="A-1",
            amount=2000,
            decision="DECLINE",
        )
        # EXACT upper boundary (t) -> included
        await _add_hist_event(
            db,
            session_id="S-WIN",
            seq=4,
            event_type="MFS_CASHOUT",
            ts_bst=t_now,
            account_id="A-1",
            amount=3000,
            decision="HOLD",
        )
        # Different account A-2 inside window -> excluded
        await _add_hist_event(
            db,
            session_id="S-WIN",
            seq=5,
            event_type="TRANSFER",
            ts_bst=t_now - timedelta(minutes=2),
            account_id="A-2",
            customer_id="C-2",
            amount=9000,
        )
        await db.commit()

        cur = TransferEvent.model_validate(
            {
                "session_id": "S-WIN",
                "seq": 6,
                "type": "TRANSFER",
                "ts": _ts_str(t_now),
                "received_at": _ts_str(t_now),
                "customer": _cust("C-1"),
                "account_id": "A-1",
                "amount": 4000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            }
        )

        engine = FeatureEngine(db)
        facts = await engine.compute_facts(
            session_id="S-WIN",
            event=cur,
            account_balance_before=50000,
            requested_facts=["f.out_count_10m", "f.out_sum_30m", "f.out_sum_30m_inc"],
        )
        assert facts["f.out_count_10m"] == 2  # seq 3 (t-10m) and seq 4 (t); seq 2 (t-10m-1s) excluded
        assert facts["f.out_sum_30m"] == 6000  # 1000 + 2000 + 3000 (excludes current 4000)
        assert facts["f.out_sum_30m_inc"] == 10000  # includes current 4000!


@pytest.mark.asyncio
async def test_all_49_features_computed_and_missing_key_returns_none(
    feat_db: async_sessionmaker[AsyncSession],
) -> None:
    """Exercise every single one of the 49 official f.* features with real history."""
    async with feat_db() as db:
        await _seed_session(db, "S-ALL49")
        await _seed_session(db, "S-OTHER")
        t_now = datetime(2026, 12, 10, 23, 50, 0, tzinfo=BST_OFFSET)

        # Noise in another session (must never leak into S-ALL49)
        await _add_hist_event(
            db,
            session_id="S-OTHER",
            seq=2,
            event_type="LOGIN",
            ts_bst=t_now - timedelta(minutes=1),
            customer_id="C-1",
            device_id="D-1",
            login_success=False,
        )

        seq = 2
        # Failed & successful logins (multiple devices/customers)
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="LOGIN",
            ts_bst=t_now - timedelta(minutes=50), customer_id="C-1", device_id="D-1", login_success=False,
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="LOGIN",
            ts_bst=t_now - timedelta(minutes=10, seconds=59), customer_id="C-1", device_id="D-2", login_success=False,
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="LOGIN",
            ts_bst=t_now - timedelta(minutes=5), customer_id="C-1", device_id="D-1", login_success=True,
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="LOGIN",
            ts_bst=t_now - timedelta(minutes=4), customer_id="C-2", device_id="D-1", login_success=True,
        ); seq += 1
        # SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="SIM_SWAP",
            ts_bst=t_now - timedelta(minutes=15), customer_id="C-1", account_id=None, device_id=None,
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="DEVICE_CHANGE",
            ts_bst=t_now - timedelta(minutes=12), customer_id="C-1", account_id=None, device_id=None, new_device_id="D-NEW",
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="PASSWORD_RESET",
            ts_bst=t_now - timedelta(minutes=8), customer_id="C-1", account_id=None, device_id="D-1", reset_method="SMS_OTP",
        ); seq += 1
        # BILL_PAY, MFS_CASHOUT, CARD_TXN, TRANSFER
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="BILL_PAY",
            ts_bst=t_now - timedelta(minutes=7), customer_id="C-1", account_id="A-1", device_id=None, amount=500,
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="MFS_CASHOUT",
            ts_bst=t_now - timedelta(minutes=6), customer_id="C-1", account_id="A-1", device_id="D-1", agent_id="AG-1", amount=12000, memo="cash memo",
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="CARD_TXN",
            ts_bst=t_now - timedelta(minutes=4), customer_id="C-1", account_id="A-1", card_id="CARD-1", device_id=None, amount=80,
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="CARD_TXN",
            ts_bst=t_now - timedelta(minutes=3), customer_id="C-1", account_id="A-1", card_id="CARD-1", device_id=None, amount=2500,
        ); seq += 1
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="TRANSFER",
            ts_bst=t_now - timedelta(minutes=2), customer_id="C-1", account_id="A-1", device_id="D-1", counterparty_account_id="X-CP", amount=15000, counterparty_is_new=True, memo="first tr",
        ); seq += 1
        # Latest transfer has memo=None -> f.last_memo and f.last_out_memo MUST be None!
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="TRANSFER",
            ts_bst=t_now - timedelta(minutes=1), customer_id="C-1", account_id="A-1", device_id="D-1", counterparty_account_id="X-CP", amount=3000, counterparty_is_new=False, memo=None,
        ); seq += 1
        # Another sender A-2 to same payee X-CP
        await _add_hist_event(
            db, session_id="S-ALL49", seq=seq, event_type="TRANSFER",
            ts_bst=t_now - timedelta(minutes=1), customer_id="C-2", account_id="A-2", device_id="D-9", counterparty_account_id="X-CP", amount=1000, counterparty_is_new=True,
        ); seq += 1
        await db.commit()

        engine = FeatureEngine(db)

        # 1. Evaluate all 49 features on a TRANSFER event
        cur_tr = TransferEvent.model_validate(
            {
                "session_id": "S-ALL49",
                "seq": seq,
                "type": "TRANSFER",
                "ts": _ts_str(t_now),
                "received_at": _ts_str(t_now),
                "customer": _cust("C-1"),
                "account_id": "A-1",
                "amount": 5000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-CP", "bank": "B", "name": "N", "first_seen": None},
            }
        )
        tr_facts = await engine.compute_facts(
            session_id="S-ALL49",
            event=cur_tr,
            account_balance_before=50000,
            requested_facts=list(FEATURE_SPECS.keys()),
        )
        assert len(tr_facts) == 49
        # Missing card_id on TRANSFER -> all card features MUST be None (not 0!)
        for card_feat in (
            "f.card_30m", "f.card_cnt_5m", "f.card_count_10m",
            "f.card_max_120m", "f.card_max_30m", "f.card_txn_15m", "f.small_card_10m",
        ):
            assert tr_facts[card_feat] is None

        assert tr_facts["f.agents_90m"] == 1  # AG-1 from earlier MFS_CASHOUT; current TRANSFER doesn't qualify
        assert tr_facts["f.bills_20m"] == 1
        assert tr_facts["f.cash_count_60m"] == 1
        assert tr_facts["f.cash_max_45m"] == 12000
        assert tr_facts["f.cashouts_10m"] == 1
        assert tr_facts["f.cp_senders_30m"] == 2  # A-1 and A-2 (current A-1 already in set)
        assert tr_facts["f.cust_amt_60m"] == 18000  # 15000 + 3000 (LOGINs skipped)
        assert tr_facts["f.dev_big_60m"] == 2  # MFS 12000 + TR 15000 (>= 10000)
        assert tr_facts["f.dev_fail_30m"] == 0  # D-1 failed login was 50m ago
        assert tr_facts["f.dev_people_60m"] == 2  # C-1 and C-2 on D-1
        assert tr_facts["f.devices_60m"] == 2  # D-1 and D-2 for C-1
        assert tr_facts["f.failed_25m"] == 1
        assert tr_facts["f.failed_logins_20m"] == 1
        assert tr_facts["f.failed_logins_30m"] == 1
        assert tr_facts["f.failed_logins_45m"] == 1
        assert tr_facts["f.failed_logins_60m"] == 2
        assert tr_facts["f.last_memo"] is None  # latest transfer had memo=None
        assert tr_facts["f.last_out_memo"] is None
        assert tr_facts["f.last_reset_method"] == "SMS_OTP"
        assert tr_facts["f.mins_since_device_change"] == 12
        assert tr_facts["f.mins_since_fail"] == 10  # 10m 59s floored to 10
        assert tr_facts["f.mins_since_login"] == 5
        assert tr_facts["f.mins_since_out"] == 1
        assert tr_facts["f.mins_since_reset"] == 8
        assert tr_facts["f.mins_since_sim_swap"] == 15
        assert tr_facts["f.new_device"] == "D-NEW"
        assert tr_facts["f.out_cnt_60m"] == 6
        assert tr_facts["f.out_count_10m"] == 6
        assert tr_facts["f.out_new_sum_90m"] == 15000
        assert tr_facts["f.out_sum_30m"] == 33080  # 500+12000+80+2500+15000+3000
        assert tr_facts["f.out_sum_30m_inc"] == 38080  # +5000 current
        assert tr_facts["f.payers_60m"] == 2
        assert tr_facts["f.senders_15m"] == 2
        assert tr_facts["f.senders_to_cp_60m"] == 2
        assert tr_facts["f.tr_max_60m"] == 15000

        # 2. Evaluate all card features on CARD_TXN (testing f.card_max_120m includes_current=True)
        cur_card = CardTxnEvent.model_validate(
            {
                "session_id": "S-ALL49",
                "seq": seq,
                "type": "CARD_TXN",
                "ts": _ts_str(t_now),
                "received_at": _ts_str(t_now),
                "customer": _cust("C-1"),
                "account_id": "A-1",
                "amount": 9999,
                "card_id": "CARD-1",
                "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
                "entry_mode": "ONLINE",
            }
        )
        card_facts = await engine.compute_facts(
            session_id="S-ALL49",
            event=cur_card,
            account_balance_before=50000,
            requested_facts=[
                "f.card_cnt_5m",
                "f.card_count_10m",
                "f.card_txn_15m",
                "f.card_30m",
                "f.card_max_30m",
                "f.card_max_120m",
                "f.small_card_10m",
            ],
        )
        assert card_facts == {
            "f.card_cnt_5m": 2,
            "f.card_count_10m": 2,
            "f.card_txn_15m": 2,
            "f.card_30m": 2,
            "f.card_max_30m": 2500,  # excludes current 9999
            "f.card_max_120m": 9999,  # includes current 9999!
            "f.small_card_10m": 1,  # only the 80 Taka charge (<= 100)
        }

        # 3. Evaluate f.agents_90m on MFS_CASHOUT with new agent AG-2 (includes_current=True)
        cur_mfs = MfsCashoutEvent.model_validate(
            {
                "session_id": "S-ALL49",
                "seq": seq,
                "type": "MFS_CASHOUT",
                "ts": _ts_str(t_now),
                "received_at": _ts_str(t_now),
                "customer": _cust("C-1"),
                "account_id": "A-1",
                "amount": 1000,
                "agent_id": "AG-2",
                "geo": "Dhaka",
            }
        )
        mfs_facts = await engine.compute_facts(
            session_id="S-ALL49",
            event=cur_mfs,
            account_balance_before=50000,
            requested_facts=["f.agents_90m"],
        )
        assert mfs_facts["f.agents_90m"] == 2  # AG-1 + current AG-2
