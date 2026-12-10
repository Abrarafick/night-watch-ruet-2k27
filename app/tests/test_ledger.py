from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db_session_factory
from app.core.time_utils import parse_bst_timestamp
from app.main import create_app
from app.models import AccountModel, Base, HoldModel
from app.services.ledger_service import LedgerService


@pytest.fixture
async def ledger_db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "ledger_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 30},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_conn: Any, _record: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def _customer(cid: str = "C-101") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }


def _session_start(
    session_id: str,
    *,
    accounts: list[dict[str, Any]],
    default_decision: str = "APPROVE",
    default_reason: str = "NONE",
    hold_capacity_per_hour: int = 2,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": 500,
            "accounts": accounts,
            "rules": {
                "version": "R-1",
                "default": {"decision": default_decision, "reason": default_reason},
                "rules": [],
            },
        },
    }


def _transfer(
    session_id: str,
    seq: int,
    *,
    account_id: str = "A-101",
    customer_id: str = "C-101",
    amount: int = 10000,
    rail: str = "NPSB",
    cp_account_id: str = "X-771",
    ts: str = "2026-12-10T22:35:00+06:00",
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-01",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_account_id,
            "bank": "Byte City Bank" if rail == "INTERNAL" else "Eastern Bank",
            "name": "Payee",
            "first_seen": None,
        },
    }


def _verdict(
    session_id: str,
    seq: int,
    *,
    ref_seq: int,
    verdict: str,
    ts: str = "2026-12-10T22:45:00+06:00",
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": ts,
        "received_at": ts,
        "ref_seq": ref_seq,
        "verdict": verdict,
    }


@pytest.mark.asyncio
async def test_money_in_approved_out_internal_transfer_and_insufficient_funds(
    ledger_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: ledger_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        start = _session_start(
            "S-LED-1",
            accounts=[
                {"account_id": "A-101", "customer_id": "C-101", "balance": 50000},
                {"account_id": "A-102", "customer_id": "C-102", "balance": 10000},
            ],
        )
        assert (await client.post("/decide", json=start)).status_code == 200

        # SALARY_CREDIT +20000 -> 70000
        sal = {
            "session_id": "S-LED-1",
            "seq": 2,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:31:00+06:00",
            "received_at": "2026-12-10T22:31:00+06:00",
            "customer": _customer("C-101"),
            "account_id": "A-101",
            "amount": 20000,
            "source": "Employer",
        }
        r2 = await client.post("/decide", json=sal)
        assert r2.status_code == 200
        assert r2.json()["decision"] == "APPROVE"
        assert r2.json()["balance_after"] == 70000
        assert isinstance(r2.json()["balance_after"], int)

        # REMITTANCE_IN +5000 -> 75000
        rem = {
            "session_id": "S-LED-1",
            "seq": 3,
            "type": "REMITTANCE_IN",
            "ts": "2026-12-10T22:32:00+06:00",
            "received_at": "2026-12-10T22:32:00+06:00",
            "customer": _customer("C-101"),
            "account_id": "A-101",
            "amount": 5000,
            "source_country": "MY",
        }
        r3 = await client.post("/decide", json=rem)
        assert r3.status_code == 200
        assert r3.json()["balance_after"] == 75000

        # Approved INTERNAL transfer 25000: A-101 -> 50000, A-102 -> 35000 immediately
        r4 = await client.post(
            "/decide",
            json=_transfer(
                "S-LED-1",
                4,
                amount=25000,
                rail="INTERNAL",
                cp_account_id="A-102",
                ts="2026-12-10T22:33:00+06:00",
            ),
        )
        assert r4.status_code == 200
        assert r4.json()["decision"] == "APPROVE"
        assert r4.json()["balance_after"] == 50000

        async with ledger_db() as db:
            a1 = await db.get(AccountModel, ("S-LED-1", "A-101"))
            a2 = await db.get(AccountModel, ("S-LED-1", "A-102"))
            assert a1 is not None and a1.posted_balance == 50000 and a1.reserved_balance == 0
            assert a2 is not None and a2.posted_balance == 35000 and a2.reserved_balance == 0

        # Insufficient funds (60000 > 50000) -> DECLINE INSUFFICIENT_FUNDS, balance unchanged
        r5 = await client.post(
            "/decide",
            json=_transfer("S-LED-1", 5, amount=60000, ts="2026-12-10T22:34:00+06:00"),
        )
        assert r5.status_code == 200
        assert r5.json()["decision"] == "DECLINE"
        assert r5.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert r5.json()["balance_after"] == 50000


@pytest.mark.asyncio
async def test_hold_release_fraud_capture_legit_and_internal_credit(
    ledger_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: ledger_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Default HOLD with capacity 5 to exercise HOLD + verdicts end-to-end
        start = _session_start(
            "S-LED-2",
            accounts=[
                {"account_id": "A-101", "customer_id": "C-101", "balance": 100000},
                {"account_id": "A-102", "customer_id": "C-102", "balance": 20000},
            ],
            default_decision="HOLD",
            default_reason="ACCOUNT_TAKEOVER",
            hold_capacity_per_hour=5,
        )
        assert (await client.post("/decide", json=start)).status_code == 200

        # seq 2: HOLD external transfer 15000 -> posted=100000, reserved=15000, avail=85000
        r2 = await client.post(
            "/decide",
            json=_transfer("S-LED-2", 2, amount=15000, cp_account_id="X-FRAUD", ts="2026-12-10T22:35:00+06:00"),
        )
        assert r2.json()["decision"] == "HOLD"
        assert r2.json()["balance_after"] == 85000

        # seq 3: HOLD INTERNAL transfer 30000 to A-102 -> avail=55000, A-102 STILL 20000
        r3 = await client.post(
            "/decide",
            json=_transfer(
                "S-LED-2",
                3,
                amount=30000,
                rail="INTERNAL",
                cp_account_id="A-102",
                ts="2026-12-10T22:36:00+06:00",
            ),
        )
        assert r3.json()["decision"] == "HOLD"
        assert r3.json()["balance_after"] == 55000

        async with ledger_db() as db:
            a1 = await db.get(AccountModel, ("S-LED-2", "A-101"))
            a2 = await db.get(AccountModel, ("S-LED-2", "A-102"))
            assert a1 is not None and a1.posted_balance == 100000 and a1.reserved_balance == 45000
            assert a2 is not None and a2.posted_balance == 20000

        # seq 4: ANALYST_VERDICT FRAUD on seq 2 -> releases 15000, marks X-FRAUD confirmed_fraud
        r4 = await client.post(
            "/decide",
            json=_verdict("S-LED-2", 4, ref_seq=2, verdict="FRAUD", ts="2026-12-10T22:40:00+06:00"),
        )
        assert r4.status_code == 200
        assert r4.json()["decision"] == "ACK"

        async with ledger_db() as db:
            a1 = await db.get(AccountModel, ("S-LED-2", "A-101"))
            hold2 = await db.get(HoldModel, ("S-LED-2", 2))
            ledger = LedgerService(db)
            assert a1 is not None and a1.posted_balance == 100000 and a1.reserved_balance == 30000
            assert a1.available_balance == 70000
            assert hold2 is not None and hold2.status == "RELEASED"
            assert await ledger.is_confirmed_fraud_payee(session_id="S-LED-2", payee_account_id="X-FRAUD")

        # seq 5: Repeated FRAUD verdict on seq 2 -> no double release!
        r5 = await client.post(
            "/decide",
            json=_verdict("S-LED-2", 5, ref_seq=2, verdict="FRAUD", ts="2026-12-10T22:41:00+06:00"),
        )
        assert r5.status_code == 200

        # seq 6: ANALYST_VERDICT LEGIT on seq 3 (INTERNAL) -> captures 30000 & credits A-102 to 50000
        r6 = await client.post(
            "/decide",
            json=_verdict("S-LED-2", 6, ref_seq=3, verdict="LEGIT", ts="2026-12-10T22:42:00+06:00"),
        )
        assert r6.status_code == 200

        async with ledger_db() as db:
            a1 = await db.get(AccountModel, ("S-LED-2", "A-101"))
            a2 = await db.get(AccountModel, ("S-LED-2", "A-102"))
            hold3 = await db.get(HoldModel, ("S-LED-2", 3))
            assert a1 is not None and a1.posted_balance == 70000 and a1.reserved_balance == 0
            assert a1.available_balance == 70000
            assert a2 is not None and a2.posted_balance == 50000 and a2.available_balance == 50000
            assert hold3 is not None and hold3.status == "CAPTURED"


@pytest.mark.asyncio
async def test_analyst_capacity_dhaka_hour_never_replenishes_and_resets_next_hour(
    ledger_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: ledger_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Capacity = 1 per Dhaka hour
        start = _session_start(
            "S-CAP",
            accounts=[{"account_id": "A-101", "customer_id": "C-101", "balance": 100000}],
            default_decision="HOLD",
            default_reason="MULE_ACTIVITY",
            hold_capacity_per_hour=1,
        )
        assert (await client.post("/decide", json=start)).status_code == 200

        # seq 2 at 22:35 -> uses the 1 slot for hour 22
        r2 = await client.post(
            "/decide",
            json=_transfer("S-CAP", 2, amount=10000, ts="2026-12-10T22:35:00+06:00"),
        )
        assert r2.json()["decision"] == "HOLD"
        assert r2.json()["balance_after"] == 90000

        # seq 3: resolve seq 2 as FRAUD -> capacity MUST NOT return during hour 22
        assert (
            await client.post(
                "/decide",
                json=_verdict("S-CAP", 3, ref_seq=2, verdict="FRAUD", ts="2026-12-10T22:40:00+06:00"),
            )
        ).status_code == 200

        # seq 4 at 22:59 -> capacity exhausted -> downgraded to APPROVE HOLD_CAPACITY_EXCEEDED
        r4 = await client.post(
            "/decide",
            json=_transfer("S-CAP", 4, amount=10000, ts="2026-12-10T22:59:00+06:00"),
        )
        assert r4.json()["decision"] == "APPROVE"
        assert r4.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r4.json()["balance_after"] == 90000  # 100000 (after release) - 10000 approved debit

        # seq 5 at 23:00 -> new Dhaka hour bucket -> HOLD allowed again!
        r5 = await client.post(
            "/decide",
            json=_transfer("S-CAP", 5, amount=5000, ts="2026-12-10T23:00:00+06:00"),
        )
        assert r5.json()["decision"] == "HOLD"
        assert r5.json()["balance_after"] == 85000


@pytest.mark.asyncio
async def test_freeze_blocks_money_out_but_allows_money_in_and_fraud_verdict_on_approved_transfer(
    ledger_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: ledger_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        start = _session_start(
            "S-FRZ",
            accounts=[{"account_id": "A-101", "customer_id": "C-101", "balance": 50000}],
            default_decision="APPROVE",
        )
        assert (await client.post("/decide", json=start)).status_code == 200

        # seq 2: Approved transfer to X-SCAM
        r2 = await client.post(
            "/decide",
            json=_transfer("S-FRZ", 2, amount=10000, cp_account_id="X-SCAM", ts="2026-12-10T22:35:00+06:00"),
        )
        assert r2.json()["decision"] == "APPROVE"
        assert r2.json()["balance_after"] == 40000

        # seq 3: FRAUD verdict on already-APPROVED transfer -> no balance refund, but X-SCAM confirmed fraud!
        r3 = await client.post(
            "/decide",
            json=_verdict("S-FRZ", 3, ref_seq=2, verdict="FRAUD", ts="2026-12-10T22:36:00+06:00"),
        )
        assert r3.status_code == 200

        # Apply freeze directly via LedgerService (simulating Step 6 DECLINE + freeze=True)
        async with ledger_db() as db:
            ledger = LedgerService(db)
            assert await ledger.is_confirmed_fraud_payee(session_id="S-FRZ", payee_account_id="X-SCAM")
            bal = await ledger.apply_money_out_decision(
                session_id="S-FRZ",
                seq=3,
                account_id="A-101",
                amount=1000,
                decision="DECLINE",
                freeze=True,
            )
            await db.commit()
            assert bal == 40000

        # seq 4: Money-out on frozen account -> DECLINE ACCOUNT_FROZEN (even if amount > balance)
        r4 = await client.post(
            "/decide",
            json=_transfer("S-FRZ", 4, amount=999999, ts="2026-12-10T22:40:00+06:00"),
        )
        assert r4.json()["decision"] == "DECLINE"
        assert r4.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert r4.json()["balance_after"] == 40000

        # seq 5: SALARY_CREDIT on frozen account -> STILL CREDITED!
        sal = {
            "session_id": "S-FRZ",
            "seq": 5,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:45:00+06:00",
            "received_at": "2026-12-10T22:45:00+06:00",
            "customer": _customer("C-101"),
            "account_id": "A-101",
            "amount": 25000,
            "source": "Employer",
        }
        r5 = await client.post("/decide", json=sal)
        assert r5.json()["decision"] == "APPROVE"
        assert r5.json()["balance_after"] == 65000
