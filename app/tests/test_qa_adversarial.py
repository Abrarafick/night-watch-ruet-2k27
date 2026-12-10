from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.database import get_db_session_factory
from app.engine.rule_compiler import compile_rule
from app.main import create_app
from app.models import AccountModel, Base
from app.schemas.events import RuleInputConfig
from app.services.ledger_service import LedgerService


@pytest.fixture
async def qa_db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "qa_adversarial.db"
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


def test_qa_event_type_natural_english_compilation() -> None:
    r1 = compile_rule(
        RuleInputConfig(
            id="R-EV-1",
            priority=10,
            enabled=True,
            text="If it's a card payment, hold it for the analysts as card testing, and keep checking the rest.",
        )
    )
    assert r1.when.to_dict() == {"fact": "event.type", "op": "eq", "value": "CARD_TXN"}

    r2 = compile_rule(
        RuleInputConfig(
            id="R-EV-2",
            priority=10,
            enabled=True,
            text="If this event is an MFS cash-out, decline it as mule activity, and don't check any further rules.",
        )
    )
    assert r2.when.to_dict() == {"fact": "event.type", "op": "eq", "value": "MFS_CASHOUT"}


def test_qa_database_url_normalization_for_paas_postgres() -> None:
    s = Settings(
        database_url="postgres://user:pass@ep-cool.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert s.async_database_url == "postgresql+asyncpg://user:pass@ep-cool.neon.tech/neondb?ssl=require"


@pytest.mark.asyncio
async def test_qa_unhandled_exception_does_not_leak_stack_trace() -> None:
    app = create_app()

    @app.get("/_boom_test")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("sensitive internal db password detail")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.get("/_boom_test")
        assert resp.status_code == 500
        assert resp.json() == {"error": "INTERNAL_SERVER_ERROR"}
        assert "sensitive" not in resp.text


@pytest.mark.asyncio
async def test_qa_analyst_verdict_future_nonmoney_and_self_internal_transfer(
    qa_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: qa_db

    customer = {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }

    start = {
        "session_id": "S-QA",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-SIM-NULL",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the customer's SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
                    }
                ],
            },
        },
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=start)).status_code == 200

        # seq 2: VERDICT referencing future seq 99 -> no error, no balance effect
        r2 = await client.post(
            "/decide",
            json={
                "session_id": "S-QA",
                "seq": 2,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "ref_seq": 99,
                "verdict": "FRAUD",
            },
        )
        assert r2.status_code == 200
        assert r2.json()["decision"] == "ACK"

        # seq 3: INTERNAL self-transfer A-1 -> A-1 (SIM never swapped -> f.mins_since_sim_swap=None -> APPROVE)
        r3 = await client.post(
            "/decide",
            json={
                "session_id": "S-QA",
                "seq": 3,
                "type": "TRANSFER",
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "customer": customer,
                "account_id": "A-1",
                "amount": 10000,
                "rail": "INTERNAL",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "A-1",
                    "bank": "Byte City Bank",
                    "name": "Self",
                    "first_seen": None,
                },
            },
        )
        assert r3.status_code == 200
        assert r3.json()["decision"] == "APPROVE"
        assert r3.json()["balance_after"] == 50000  # debited 10k and credited 10k atomically
        assert r3.json()["facts"] == {"f.mins_since_sim_swap": None}

        # seq 4: VERDICT on non-money seq 1 -> no money effect
        r4 = await client.post(
            "/decide",
            json={
                "session_id": "S-QA",
                "seq": 4,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:03:00+06:00",
                "received_at": "2026-12-10T22:03:00+06:00",
                "ref_seq": 1,
                "verdict": "LEGIT",
            },
        )
        assert r4.status_code == 200

    async with qa_db() as db:
        acct = await db.get(AccountModel, ("S-QA", "A-1"))
        ledger = LedgerService(db)
        assert acct is not None and acct.posted_balance == 50000 and acct.reserved_balance == 0
        assert not await ledger.is_confirmed_fraud_payee(session_id="S-QA", payee_account_id="A-1")
