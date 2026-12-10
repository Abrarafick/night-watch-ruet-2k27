import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db_session_factory
from app.core.exceptions import CompilationFailedError
from app.main import create_app
from app.models import (
    AccountModel,
    Base,
    CachedResponseModel,
    EventModel,
    RulesetModel,
    SessionModel,
)
from app.schemas.events import RulesetConfig
from app.services.event_validator import EventValidator
from app.services.session_service import SessionLockRegistry, SessionService


def _session_start_payload(
    session_id: str,
    *,
    accounts: list[dict[str, Any]] | None = None,
    version: str = "R-1",
    gap_timeout_ms: int = 200,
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
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            or [
                {"account_id": "A-101", "customer_id": "C-101", "balance": 80000},
                {"account_id": "A-102", "customer_id": "C-102", "balance": 50000},
            ],
            "rules": {
                "version": version,
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-01",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is 50000 Taka or more, hold it for the analysts as an account takeover, and keep checking the rest.",
                    }
                ],
            },
        },
    }


def _login_payload(session_id: str, seq: int, *, success: bool = False) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": f"2026-12-10T22:3{min(seq, 9)}:00+06:00",
        "received_at": f"2026-12-10T22:3{min(seq, 9)}:02+06:00",
        "customer": {
            "id": "C-101",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 365,
            "last_active_days": 1,
            "avg_monthly_out": 30000,
            "home_geo": "Rajshahi",
        },
        "device_id": "D-01",
        "geo": "Dhaka",
        "success": success,
    }


def _rules_update_payload(session_id: str, seq: int, version: str = "R-2") -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": f"2026-12-10T22:4{min(seq, 9)}:00+06:00",
        "received_at": f"2026-12-10T22:4{min(seq, 9)}:00+06:00",
        "rules": {
            "version": version,
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        },
    }


@pytest.fixture
async def isolated_db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "nightwatch_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 30},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_session_start_loads_accounts_ruleset_and_idempotency(
    isolated_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    lock_reg = SessionLockRegistry()
    app.dependency_overrides[get_db_session_factory] = lambda: isolated_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        start_payload = _session_start_payload("S-100")
        resp1 = await client.post("/decide", json=start_payload)
        assert resp1.status_code == 200
        assert resp1.json() == {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }

        # Duplicate with reordered JSON keys must hit canonical cache and return exact response
        reordered_json = json.dumps(start_payload, sort_keys=False)
        resp2 = await client.post(
            "/decide", content=reordered_json, headers={"content-type": "application/json"}
        )
        assert resp2.status_code == 200
        assert resp2.json() == resp1.json()

        # Verify DB state: 1 session, 2 accounts, 1 ruleset, 1 event, 1 cached response
        async with isolated_db() as db:
            sess = await db.get(SessionModel, "S-100")
            assert sess is not None
            assert sess.next_expected_seq == 2
            assert sess.active_ruleset_id is not None

            accts = (
                await db.execute(select(AccountModel).where(AccountModel.session_id == "S-100"))
            ).scalars().all()
            assert {a.account_id: a.available_balance for a in accts} == {
                "A-101": 80000,
                "A-102": 50000,
            }

            ev_count = (
                await db.execute(
                    select(func.count()).select_from(EventModel).where(EventModel.session_id == "S-100")
                )
            ).scalar_one()
            assert ev_count == 1

            cache_count = (
                await db.execute(
                    select(func.count())
                    .select_from(CachedResponseModel)
                    .where(CachedResponseModel.session_id == "S-100")
                )
            ).scalar_one()
            assert cache_count == 1
    assert lock_reg is not None


@pytest.mark.asyncio
async def test_payload_mismatch_and_stale_seq_and_unknown_session(
    isolated_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: isolated_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Unknown session -> 400 UNKNOWN_SESSION
        r_unk = await client.post("/decide", json=_login_payload("S-NOPE", seq=2))
        assert r_unk.status_code == 400
        assert r_unk.json() == {"error": "UNKNOWN_SESSION"}

        # Start session S-200
        assert (await client.post("/decide", json=_session_start_payload("S-200"))).status_code == 200

        # Process seq=3 (skipping seq=2) -> advances next_expected_seq to 4
        r3 = await client.post("/decide", json=_login_payload("S-200", seq=3, success=False))
        assert r3.status_code == 200

        # Same seq=3 with different payload -> 409 PAYLOAD_MISMATCH
        r3_diff = await client.post("/decide", json=_login_payload("S-200", seq=3, success=True))
        assert r3_diff.status_code == 409
        assert r3_diff.json() == {"error": "PAYLOAD_MISMATCH"}

        # Skipped seq=2 arrives late -> 409 STALE_SEQ
        r2_stale = await client.post("/decide", json=_login_payload("S-200", seq=2))
        assert r2_stale.status_code == 409
        assert r2_stale.json() == {"error": "STALE_SEQ"}


@pytest.mark.asyncio
async def test_422_compilation_failure_is_cached_and_consumes_seq(
    isolated_db: async_sessionmaker[AsyncSession],
) -> None:
    def _failing_compiler(ruleset: RulesetConfig) -> list[dict[str, Any]]:
        if ruleset.version == "R-BROKEN":
            raise CompilationFailedError("Cannot compile ruleset")
        return [r.model_dump() for r in ruleset.rules]

    lock_reg = SessionLockRegistry()
    validator = EventValidator()

    async with isolated_db() as db:
        svc = SessionService(
            db_session=db,
            validator=validator,
            lock_registry=lock_reg,
            ruleset_compiler=_failing_compiler,
        )

        # 1. Failed SESSION_START -> 422 cached, session & accounts exist with active_ruleset_id=None
        p_start = _session_start_payload("S-422", version="R-BROKEN")
        _, ev_start = validator.parse_and_validate(json.dumps(p_start).encode())
        res1 = await svc.process_event(p_start, ev_start)
        assert res1.status_code == 422
        assert res1.body == {"error": "COMPILATION_FAILED"}

        # Duplicate of failed SESSION_START returns exact cached 422
        res1_dup = await svc.process_event(p_start, ev_start)
        assert res1_dup.status_code == 422
        assert res1_dup.body == {"error": "COMPILATION_FAILED"}

        sess = await db.get(SessionModel, "S-422")
        assert sess is not None
        assert sess.active_ruleset_id is None
        assert sess.next_expected_seq == 2

        # 2. Valid RULES_UPDATE succeeds -> sets active_ruleset_id
        p_upd_ok = _rules_update_payload("S-422", seq=2, version="R-OK")
        _, ev_upd_ok = validator.parse_and_validate(json.dumps(p_upd_ok).encode())
        res2 = await svc.process_event(p_upd_ok, ev_upd_ok)
        assert res2.status_code == 200
        await db.refresh(sess)
        prev_ruleset_id = sess.active_ruleset_id
        assert prev_ruleset_id is not None

        # 3. Failed RULES_UPDATE -> 422 cached, previous active_ruleset_id preserved, seq consumed
        p_upd_bad = _rules_update_payload("S-422", seq=3, version="R-BROKEN")
        _, ev_upd_bad = validator.parse_and_validate(json.dumps(p_upd_bad).encode())
        res3 = await svc.process_event(p_upd_bad, ev_upd_bad)
        assert res3.status_code == 422
        assert res3.body == {"error": "COMPILATION_FAILED"}

        await db.refresh(sess)
        assert sess.active_ruleset_id == prev_ruleset_id
        assert sess.next_expected_seq == 4

        # Duplicate returns cached 422
        res3_dup = await svc.process_event(p_upd_bad, ev_upd_bad)
        assert res3_dup.status_code == 422


@pytest.mark.asyncio
async def test_concurrent_duplicate_requests_apply_once(
    isolated_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: isolated_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        start_payload = _session_start_payload("S-CONC")
        # Fire 10 simultaneous identical SESSION_START requests
        start_responses = await asyncio.gather(
            *[client.post("/decide", json=start_payload) for _ in range(10)]
        )
        assert all(r.status_code == 200 for r in start_responses)

        # Fire 10 simultaneous identical LOGIN requests for seq=2
        login_payload = _login_payload("S-CONC", seq=2)
        login_responses = await asyncio.gather(
            *[client.post("/decide", json=login_payload) for _ in range(10)]
        )
        assert all(r.status_code == 200 for r in login_responses)

    async with isolated_db() as db:
        events_count = (
            await db.execute(
                select(func.count()).select_from(EventModel).where(EventModel.session_id == "S-CONC")
            )
        ).scalar_one()
        assert events_count == 2

        rulesets_count = (
            await db.execute(
                select(func.count())
                .select_from(RulesetModel)
                .where(RulesetModel.session_id == "S-CONC")
            )
        ).scalar_one()
        assert rulesets_count == 1


@pytest.mark.asyncio
async def test_simultaneous_independent_sessions_have_zero_leakage(
    isolated_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: isolated_db

    async def _run_night(client: AsyncClient, idx: int) -> None:
        sid = f"S-NIGHT-{idx}"
        opening = 10_000 * (idx + 1)
        start = _session_start_payload(
            sid,
            accounts=[{"account_id": "A-SHARED-NAME", "customer_id": "C-101", "balance": opening}],
            version=f"R-{idx}",
        )
        r1 = await client.post("/decide", json=start)
        assert r1.status_code == 200

        r2 = await client.post("/decide", json=_login_payload(sid, seq=2))
        assert r2.status_code == 200

        r3 = await client.post("/decide", json=_rules_update_payload(sid, seq=3, version=f"R-{idx}-v2"))
        assert r3.status_code == 200

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        await asyncio.gather(*[_run_night(client, i) for i in range(5)])

    async with isolated_db() as db:
        for i in range(5):
            sid = f"S-NIGHT-{i}"
            acct = await db.get(AccountModel, (sid, "A-SHARED-NAME"))
            assert acct is not None
            assert acct.opening_balance == 10_000 * (i + 1)

            sess = await db.get(SessionModel, sid)
            assert sess is not None
            assert sess.next_expected_seq == 4

            ev_count = (
                await db.execute(
                    select(func.count()).select_from(EventModel).where(EventModel.session_id == sid)
                )
            ).scalar_one()
            assert ev_count == 3
