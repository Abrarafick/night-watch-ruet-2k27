import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db_session_factory
from app.main import create_app
from app.models import Base


@pytest.fixture
async def pipeline_db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "pipeline_test.db"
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


@pytest.mark.asyncio
async def test_night_0_full_end_to_end_replay_exact_match(
    pipeline_db: async_sessionmaker[AsyncSession],
) -> None:
    """Replay Night_Watch_Night_0.json end-to-end (including [4, 3] OOO wave) and verify every graded field."""
    night_0 = json.loads(Path("Night_Watch_Night_0.json").read_text(encoding="utf-8"))
    deliveries = night_0["deliveries"]
    by_seq = {d["event"]["seq"]: d for d in deliveries}

    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: pipeline_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # seq 1: SESSION_START (sent alone first)
        r1 = await client.post("/decide", json=by_seq[1]["event"])
        assert r1.status_code == by_seq[1]["status"]
        assert r1.json() == by_seq[1]["body"]

        # seq 2: failed LOGIN
        r2 = await client.post("/decide", json=by_seq[2]["event"])
        assert r2.status_code == by_seq[2]["status"]
        assert r2.json() == by_seq[2]["body"]

        # OOO wave: seq 4 arrives BEFORE seq 3 (staggered 50ms)
        async def _send_seq3_delayed() -> Any:
            await asyncio.sleep(0.05)
            return await client.post("/decide", json=by_seq[3]["event"])

        r4, r3 = await asyncio.gather(
            client.post("/decide", json=by_seq[4]["event"]),
            _send_seq3_delayed(),
        )
        assert r3.status_code == by_seq[3]["status"]
        assert r3.json() == by_seq[3]["body"]
        assert r4.status_code == by_seq[4]["status"]
        assert r4.json() == by_seq[4]["body"]

        # seq 5: RULES_UPDATE (R-2)
        r5 = await client.post("/decide", json=by_seq[5]["event"])
        assert r5.status_code == by_seq[5]["status"]
        assert r5.json() == by_seq[5]["body"]

        # seq 6: TRANSFER 15000 -> HOLD by R-ATO-03, balance_after=65000, exact 4 facts
        r6 = await client.post("/decide", json=by_seq[6]["event"])
        assert r6.status_code == by_seq[6]["status"]
        body6 = r6.json()
        expected6 = by_seq[6]["body"]
        assert body6["decision"] == expected6["decision"]
        assert body6["reason_codes"] == expected6["reason_codes"]
        assert body6["matched_rules"] == expected6["matched_rules"]
        assert body6["actions"] == expected6["actions"]
        assert body6["balance_after"] == expected6["balance_after"]
        assert body6["facts"] == expected6["facts"]
        assert isinstance(body6["explanation"], str) and len(body6["explanation"]) > 0

        # seq 7: SESSION_END
        r7 = await client.post("/decide", json=by_seq[7]["event"])
        assert r7.status_code == by_seq[7]["status"]
        assert r7.json() == by_seq[7]["body"]

        # Duplicate replay of seq 6 returns exact cached response without re-holding funds
        r6_dup = await client.post("/decide", json=by_seq[6]["event"])
        assert r6_dup.status_code == 200
        assert r6_dup.json() == body6


@pytest.mark.asyncio
async def test_complete_7_step_pipeline_freeze_capacity_insufficient_and_confirmed_fraud(
    pipeline_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: pipeline_db

    customer = {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }

    start_payload = {
        "session_id": "S-PIPE",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 1,
            "gap_timeout_ms": 500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 30000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-FRAUD-PAYEE",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the payee is a confirmed fraudster, then decline it as an account takeover, freeze the account, and don't check any further rules.",
                    },
                    {
                        "id": "R-HOLD-BIG",
                        "priority": 20,
                        "enabled": True,
                        "text": "If the amount is at least 10000 Taka, hold it for the analysts as mule activity, and keep checking the rest.",
                    },
                ],
            },
        },
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=start_payload)).status_code == 200

        # seq 2 (Step 3): Insufficient funds (50000 > 30000) -> DECLINE INSUFFICIENT_FUNDS, no rules
        tr_insuff = {
            "session_id": "S-PIPE",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:00+06:00",
            "customer": customer,
            "account_id": "A-1",
            "amount": 50000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
        }
        r2 = await client.post("/decide", json=tr_insuff)
        assert r2.json()["decision"] == "DECLINE"
        assert r2.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert r2.json()["matched_rules"] == []
        assert r2.json()["balance_after"] == 30000

        # seq 3 (Step 4 + Step 5): Matches R-HOLD-BIG -> HOLD (uses the 1 hold slot for hour 22)
        tr_hold1 = {**tr_insuff, "seq": 3, "amount": 10000, "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:00+06:00"}
        r3 = await client.post("/decide", json=tr_hold1)
        assert r3.json()["decision"] == "HOLD"
        assert r3.json()["reason_codes"] == ["MULE_ACTIVITY"]
        assert r3.json()["matched_rules"] == ["R-HOLD-BIG"]
        assert r3.json()["balance_after"] == 20000

        # seq 4 (Step 5 capacity exceeded): Matches R-HOLD-BIG, capacity=1 used -> APPROVE HOLD_CAPACITY_EXCEEDED, matched_rules preserved!
        tr_hold2 = {**tr_insuff, "seq": 4, "amount": 10000, "ts": "2026-12-10T22:15:00+06:00", "received_at": "2026-12-10T22:15:00+06:00"}
        r4 = await client.post("/decide", json=tr_hold2)
        assert r4.json()["decision"] == "APPROVE"
        assert r4.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r4.json()["matched_rules"] == ["R-HOLD-BIG"]
        assert r4.json()["balance_after"] == 10000

        # seq 5: ANALYST_VERDICT FRAUD on seq 3 -> releases 10000 (avail -> 20000) & marks X-1 confirmed_fraud!
        verdict_ev = {
            "session_id": "S-PIPE",
            "seq": 5,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:20:00+06:00",
            "received_at": "2026-12-10T22:20:00+06:00",
            "ref_seq": 3,
            "verdict": "FRAUD",
        }
        r5 = await client.post("/decide", json=verdict_ev)
        assert r5.json() == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

        # seq 6 (Step 4 + Step 6): Transfer to X-1 matches R-FRAUD-PAYEE -> DECLINE + FREEZE action!
        tr_freeze = {**tr_insuff, "seq": 6, "amount": 5000, "ts": "2026-12-10T22:25:00+06:00", "received_at": "2026-12-10T22:25:00+06:00"}
        r6 = await client.post("/decide", json=tr_freeze)
        assert r6.json()["decision"] == "DECLINE"
        assert r6.json()["reason_codes"] == ["ACCOUNT_TAKEOVER"]
        assert r6.json()["matched_rules"] == ["R-FRAUD-PAYEE"]
        assert r6.json()["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert r6.json()["facts"] == {"counterparty.confirmed_fraud": True}
        assert r6.json()["balance_after"] == 20000

        # seq 7 (Step 2): Subsequent money-out on frozen A-1 -> DECLINE ACCOUNT_FROZEN, skips rules
        tr_after_freeze = {**tr_insuff, "seq": 7, "amount": 1000, "ts": "2026-12-10T22:30:00+06:00", "received_at": "2026-12-10T22:30:00+06:00"}
        r7 = await client.post("/decide", json=tr_after_freeze)
        assert r7.json()["decision"] == "DECLINE"
        assert r7.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert r7.json()["matched_rules"] == []
        assert r7.json()["actions"] == []
        assert r7.json()["balance_after"] == 20000

        # seq 8 (Step 1): SALARY_CREDIT on frozen A-1 -> STILL CREDITED (20000 + 25000 = 45000)!
        sal_ev = {
            "session_id": "S-PIPE",
            "seq": 8,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:35:00+06:00",
            "received_at": "2026-12-10T22:35:00+06:00",
            "customer": customer,
            "account_id": "A-1",
            "amount": 25000,
            "source": "Employer",
        }
        r8 = await client.post("/decide", json=sal_ev)
        assert r8.json()["decision"] == "APPROVE"
        assert r8.json()["reason_codes"] == ["NONE"]
        assert r8.json()["matched_rules"] == []
        assert r8.json()["actions"] == []
        assert r8.json()["balance_after"] == 45000
