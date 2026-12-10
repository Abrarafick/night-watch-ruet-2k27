import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path
import random
import time
from typing import Any

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db_session_factory
from app.engine.rule_compiler import compile_ruleset_to_dicts
from app.main import create_app
from app.models import AccountModel, AnalystCapacityModel, Base, EventModel, HoldModel
from app.schemas.events import RulesetConfig


@pytest.fixture
async def campaign_db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "campaign_test.db"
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


def _customer(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }


def _make_start(
    session_id: str,
    *,
    balance: int = 100000,
    hold_capacity: int = 5,
    rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": balance},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules or [],
            },
        },
    }


def _make_transfer(
    session_id: str,
    seq: int,
    *,
    amount: int = 5000,
    cp_account_id: str = "X-1",
    ts_sec_offset: int | None = None,
) -> dict[str, Any]:
    sec = ts_sec_offset if ts_sec_offset is not None else seq
    mm, ss = divmod(sec, 60)
    ts = f"2026-12-10T22:{mm:02d}:{ss:02d}+06:00"
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": _customer("C-1"),
        "account_id": "A-1",
        "amount": amount,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_account_id,
            "bank": "Eastern Bank",
            "name": "Payee",
            "first_seen": None,
        },
    }


# ---------------------------------------------------------------------------
# 1. Official docs/Night_Watch_Night_0.json Wave-Driven Regression Fixture
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_official_docs_night_0_wave_regression(
    campaign_db: async_sessionmaker[AsyncSession],
) -> None:
    """Replay docs/Night_Watch_Night_0.json respecting exact waves & arrival order."""
    fixture_path = Path("docs/Night_Watch_Night_0.json")
    assert fixture_path.exists()
    night_0 = json.loads(fixture_path.read_text(encoding="utf-8"))
    deliveries = night_0["deliveries"]
    waves = night_0["waves"]
    by_seq = {d["event"]["seq"]: d for d in deliveries}

    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: campaign_db

    results: dict[int, tuple[int, dict[str, Any], float]] = {}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        dispatched_blocks: set[int] = set()
        for d in deliveries:
            seq = d["event"]["seq"]
            if d["wave"] == "seq":
                t0 = time.monotonic()
                resp = await client.post("/decide", json=d["event"])
                results[seq] = (resp.status_code, resp.json(), time.monotonic() - t0)
            elif d["wave"] == "ooo":
                block_idx = d["block"]
                if block_idx in dispatched_blocks:
                    continue
                dispatched_blocks.add(block_idx)
                order: list[int] = waves[block_idx]["order"]  # [4, 3]

                async def _send_staggered(target_seq: int, delay_s: float) -> None:
                    if delay_s > 0:
                        await asyncio.sleep(delay_s)
                    t0 = time.monotonic()
                    resp = await client.post("/decide", json=by_seq[target_seq]["event"])
                    results[target_seq] = (resp.status_code, resp.json(), time.monotonic() - t0)

                await asyncio.gather(
                    *[_send_staggered(s, i * 0.05) for i, s in enumerate(order)]
                )

    assert len(results) == 7
    for seq, expected_delivery in by_seq.items():
        status, body, elapsed = results[seq]
        expected_body = expected_delivery["body"]
        assert elapsed < 8.0, f"seq {seq} exceeded 8s timeout ({elapsed:.2f}s)"
        assert status == expected_delivery["status"], f"seq {seq} status mismatch"
        assert body["decision"] == expected_body["decision"]
        assert body["reason_codes"] == expected_body["reason_codes"]
        assert body["matched_rules"] == expected_body["matched_rules"]
        assert body["actions"] == expected_body["actions"]
        if "balance_after" in expected_body:
            assert body["balance_after"] == expected_body["balance_after"]
        else:
            assert body.get("balance_after") is None
        if "facts" in expected_body:
            assert body["facts"] == expected_body["facts"]

    # Explicit assertion on seq 6 expected behavior
    assert results[6][1]["decision"] == "HOLD"
    assert results[6][1]["matched_rules"] == ["R-ATO-03"]
    assert results[6][1]["balance_after"] == 65000


# ---------------------------------------------------------------------------
# 2. Property Tests (Accounting, Idempotency, Invalid-Zero-Effect, Isolation, Determinism)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_property_accounting_invariants_and_zero_duplicate_money_effects(
    campaign_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: campaign_db

    rules = [
        {
            "id": "R-HOLD-10K",
            "priority": 10,
            "enabled": True,
            "text": "If the amount is at least 10000 Taka, hold it for the analysts as mule activity, and keep checking the rest.",
        }
    ]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (
            await client.post(
                "/decide",
                json=_make_start("S-PROP", balance=50000, hold_capacity=10, rules=rules),
            )
        ).status_code == 200

        events_to_replay: list[dict[str, Any]] = [
            _make_transfer("S-PROP", 2, amount=10000),  # HOLD -> avail 40000
            _make_transfer("S-PROP", 3, amount=12000),  # HOLD -> avail 28000
            _make_transfer("S-PROP", 4, amount=5000),   # APPROVE -> avail 23000
            {
                "session_id": "S-PROP",
                "seq": 5,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "ref_seq": 2,
                "verdict": "FRAUD",  # releases 10000 -> avail 33000
            },
            {
                "session_id": "S-PROP",
                "seq": 6,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "ref_seq": 3,
                "verdict": "LEGIT",  # captures 12000 -> posted 33000, reserved 0, avail 33000
            },
        ]

        first_responses: list[dict[str, Any]] = []
        for ev in events_to_replay:
            # Interleave invalid 400 request before each valid event -> must NOT alter ledger or seq!
            bad_ev = {**ev, "amount": -999} if "amount" in ev else {"session_id": "S-PROP", "seq": ev["seq"]}
            r_bad = await client.post("/decide", json=bad_ev)
            assert r_bad.status_code == 400

            r_ok = await client.post("/decide", json=ev)
            assert r_ok.status_code == 200
            first_responses.append(r_ok.json())

            # Property check after EVERY event: available == posted - sum(OPEN holds)
            async with campaign_db() as db:
                acct = await db.get(AccountModel, ("S-PROP", "A-1"))
                open_holds_sum = (
                    await db.execute(
                        select(func.coalesce(func.sum(HoldModel.amount), 0)).where(
                            HoldModel.session_id == "S-PROP",
                            HoldModel.status == "OPEN",
                        )
                    )
                ).scalar_one()
                assert acct is not None
                assert acct.reserved_balance == open_holds_sum
                assert acct.available_balance == acct.posted_balance - open_holds_sum

        # Replay every event 2 more times with different JSON key formatting -> identical response & zero ledger drift
        for ev, expected in zip(events_to_replay, first_responses, strict=True):
            raw_alt = json.dumps(ev, indent=2, sort_keys=False)
            for _ in range(2):
                r_dup = await client.post(
                    "/decide",
                    content=raw_alt,
                    headers={"content-type": "application/json"},
                )
                assert r_dup.status_code == 200
                assert r_dup.json() == expected

        async with campaign_db() as db:
            acct = await db.get(AccountModel, ("S-PROP", "A-1"))
            cap = await db.get(AnalystCapacityModel, ("S-PROP", "2026-12-10T22"))
            assert acct is not None
            assert acct.posted_balance == 33000
            assert acct.reserved_balance == 0
            assert acct.available_balance == 33000
            assert cap is not None and cap.used_holds == 2  # never incremented by duplicates or decremented by verdicts


def test_property_rule_compilation_is_100_percent_deterministic() -> None:
    night_0 = json.loads(Path("docs/Night_Watch_Night_0.json").read_text(encoding="utf-8"))
    r2_cfg = RulesetConfig.model_validate(night_0["deliveries"][4]["event"]["rules"])
    baseline = compile_ruleset_to_dicts(r2_cfg)
    for _ in range(20):
        assert compile_ruleset_to_dicts(r2_cfg) == baseline


# ---------------------------------------------------------------------------
# 3. Load Test: 30-Request Rush-Hour Burst + Multi-Session Concurrency (< 8s)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_load_30_request_rush_hour_burst_no_double_spend_under_8s(
    campaign_db: async_sessionmaker[AsyncSession],
) -> None:
    """30 concurrent 5000-Taka transfers on a 100,000-Taka account in shuffled order."""
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: campaign_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (
            await client.post("/decide", json=_make_start("S-RUSH", balance=100000))
        ).status_code == 200

        seqs = list(range(2, 32))  # 30 requests
        rng = random.Random(42)
        rng.shuffle(seqs)

        latencies: list[float] = []

        async def _fire(seq: int) -> tuple[int, dict[str, Any]]:
            t0 = time.monotonic()
            resp = await client.post("/decide", json=_make_transfer("S-RUSH", seq, amount=5000))
            latencies.append(time.monotonic() - t0)
            assert resp.status_code == 200
            return seq, resp.json()

        t_total_start = time.monotonic()
        results = dict(await asyncio.gather(*[_fire(s) for s in seqs]))
        total_elapsed = time.monotonic() - t_total_start

        # Every individual request and the entire 30-request burst must stay well under 8s
        assert max(latencies) < 8.0
        assert total_elapsed < 8.0

        # Exact deterministic balances in seq order: seq 2..21 APPROVE (100k -> 0), seq 22..31 INSUFFICIENT_FUNDS
        for seq in range(2, 22):
            expected_bal = 100000 - (seq - 1) * 5000
            assert results[seq]["decision"] == "APPROVE"
            assert results[seq]["balance_after"] == expected_bal

        for seq in range(22, 32):
            assert results[seq]["decision"] == "DECLINE"
            assert results[seq]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert results[seq]["balance_after"] == 0

        async with campaign_db() as db:
            acct = await db.get(AccountModel, ("S-RUSH", "A-1"))
            ev_count = (
                await db.execute(
                    select(func.count()).select_from(EventModel).where(EventModel.session_id == "S-RUSH")
                )
            ).scalar_one()
            assert acct is not None and acct.posted_balance == 0 and acct.available_balance == 0
            assert ev_count == 31


@pytest.mark.asyncio
async def test_load_multi_session_concurrent_nights_with_isolation(
    campaign_db: async_sessionmaker[AsyncSession],
) -> None:
    """5 simultaneous nights x 10 events each (50 concurrent requests) with OOO pairs & zero leakage."""
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: campaign_db

    async def _run_session(client: AsyncClient, idx: int) -> None:
        sid = f"S-MULTI-{idx}"
        opening = 20000 + idx * 10000
        assert (
            await client.post("/decide", json=_make_start(sid, balance=opening))
        ).status_code == 200

        # Fire seqs 2..10 concurrently in reverse order
        responses = await asyncio.gather(
            *[
                client.post("/decide", json=_make_transfer(sid, seq, amount=1000))
                for seq in range(10, 1, -1)
            ]
        )
        assert all(r.status_code == 200 for r in responses)

    t0 = time.monotonic()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        await asyncio.gather(*[_run_session(client, i) for i in range(5)])
    elapsed = time.monotonic() - t0
    assert elapsed < 8.0

    async with campaign_db() as db:
        for i in range(5):
            sid = f"S-MULTI-{i}"
            acct = await db.get(AccountModel, (sid, "A-1"))
            assert acct is not None
            assert acct.available_balance == (20000 + i * 10000) - 9000
