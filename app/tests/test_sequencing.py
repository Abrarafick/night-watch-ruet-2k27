import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
import time
from typing import Any

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db_session_factory
from app.engine.sequencer import SequenceCoordinator
from app.main import create_app
from app.models import Base, EventModel


def _session_start(session_id: str, *, gap_timeout_ms: int = 300) -> dict[str, Any]:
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
            "accounts": [
                {"account_id": "A-101", "customer_id": "C-101", "balance": 80000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _login(
    session_id: str,
    seq: int,
    *,
    ts_minute: int,
    received_minute: int | None = None,
    success: bool = False,
) -> dict[str, Any]:
    rec_m = received_minute if received_minute is not None else ts_minute
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": f"2026-12-10T22:{ts_minute:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{rec_m:02d}:05+06:00",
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


def _sim_swap(session_id: str, seq: int, *, ts_minute: int) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SIM_SWAP",
        "ts": f"2026-12-10T22:{ts_minute:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{ts_minute:02d}:02+06:00",
        "customer": {
            "id": "C-101",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 365,
            "last_active_days": 1,
            "avg_monthly_out": 30000,
            "home_geo": "Rajshahi",
        },
    }


def _session_end(session_id: str, seq: int, *, ts_minute: int = 55) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_END",
        "ts": f"2026-12-10T22:{ts_minute:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{ts_minute:02d}:00+06:00",
    }


@pytest.fixture
async def seq_db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "sequencing_test.db"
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


class RecordingSequenceCoordinator(SequenceCoordinator):
    """Records exact DB execution order of seq numbers for assertions."""

    def __init__(self) -> None:
        super().__init__()
        self.executed_order: list[tuple[str, int]] = []

    async def _execute_single_event(self, **kwargs: Any) -> Any:
        ev = kwargs["event"]
        result = await super()._execute_single_event(**kwargs)
        self.executed_order.append((ev.session_id, ev.seq))
        return result


@pytest.mark.asyncio
async def test_seq_3_arrives_before_seq_2_executes_in_order(
    seq_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    recorder = RecordingSequenceCoordinator()
    app.state.sequence_coordinator = recorder
    app.dependency_overrides[get_db_session_factory] = lambda: seq_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=_session_start("S-3B2", gap_timeout_ms=500))).status_code == 200

        async def _send_seq2_delayed() -> Any:
            await asyncio.sleep(0.06)
            return await client.post("/decide", json=_login("S-3B2", seq=2, ts_minute=35, received_minute=50))

        t0 = time.monotonic()
        r3, r2 = await asyncio.gather(
            client.post("/decide", json=_sim_swap("S-3B2", seq=3, ts_minute=40)),
            _send_seq2_delayed(),
        )
        elapsed = time.monotonic() - t0

        assert r2.status_code == 200
        assert r3.status_code == 200
        # Completed well before the 500ms gap timeout and 8s HTTP limit
        assert elapsed < 0.4
        # Strictly processed in seq order 1 -> 2 -> 3 despite inverted arrival and received_at
        assert recorder.executed_order == [("S-3B2", 1), ("S-3B2", 2), ("S-3B2", 3)]


@pytest.mark.asyncio
async def test_seq_4_arrives_before_seq_3_night_0_pattern(
    seq_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    recorder = RecordingSequenceCoordinator()
    app.state.sequence_coordinator = recorder
    app.dependency_overrides[get_db_session_factory] = lambda: seq_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=_session_start("S-4B3", gap_timeout_ms=500))).status_code == 200
        assert (await client.post("/decide", json=_login("S-4B3", seq=2, ts_minute=32))).status_code == 200

        async def _send_seq3_delayed() -> Any:
            await asyncio.sleep(0.05)
            return await client.post("/decide", json=_login("S-4B3", seq=3, ts_minute=35, received_minute=45))

        r4, r3 = await asyncio.gather(
            client.post("/decide", json=_sim_swap("S-4B3", seq=4, ts_minute=37)),
            _send_seq3_delayed(),
        )
        assert r3.status_code == 200
        assert r4.status_code == 200
        assert recorder.executed_order == [("S-4B3", 1), ("S-4B3", 2), ("S-4B3", 3), ("S-4B3", 4)]


@pytest.mark.asyncio
async def test_missing_event_never_arrives_and_late_copy_is_stale_seq(
    seq_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    recorder = RecordingSequenceCoordinator()
    app.state.sequence_coordinator = recorder
    app.dependency_overrides[get_db_session_factory] = lambda: seq_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=_session_start("S-DROP", gap_timeout_ms=200))).status_code == 200

        # seq 2 is dropped; seq 3 and seq 4 arrive concurrently
        t0 = time.monotonic()
        r3, r4 = await asyncio.gather(
            client.post("/decide", json=_login("S-DROP", seq=3, ts_minute=35)),
            client.post("/decide", json=_sim_swap("S-DROP", seq=4, ts_minute=38)),
        )
        elapsed = time.monotonic() - t0

        assert r3.status_code == 200
        assert r4.status_code == 200
        assert 0.18 <= elapsed < 2.0  # Waited ~200ms gap timeout, well under 8s
        assert recorder.executed_order == [("S-DROP", 1), ("S-DROP", 3), ("S-DROP", 4)]

        # Late copy of dropped seq 2 arrives after gap was skipped -> 409 STALE_SEQ
        r2_late = await client.post("/decide", json=_login("S-DROP", seq=2, ts_minute=32))
        assert r2_late.status_code == 409
        assert r2_late.json() == {"error": "STALE_SEQ"}


@pytest.mark.asyncio
async def test_duplicate_pending_requests_execute_once_and_mismatch_returns_409(
    seq_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    recorder = RecordingSequenceCoordinator()
    app.state.sequence_coordinator = recorder
    app.dependency_overrides[get_db_session_factory] = lambda: seq_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=_session_start("S-DUPP", gap_timeout_ms=500))).status_code == 200

        ev3_a = _login("S-DUPP", seq=3, ts_minute=35, success=False)
        ev3_diff = _login("S-DUPP", seq=3, ts_minute=35, success=True)

        async def _send_mismatch_while_pending() -> Any:
            await asyncio.sleep(0.03)
            return await client.post("/decide", json=ev3_diff)

        async def _send_seq2_to_unblock() -> Any:
            await asyncio.sleep(0.08)
            return await client.post("/decide", json=_login("S-DUPP", seq=2, ts_minute=32))

        r3_1, r3_2, r3_bad, r2 = await asyncio.gather(
            client.post("/decide", json=ev3_a),
            client.post("/decide", json=ev3_a),
            _send_mismatch_while_pending(),
            _send_seq2_to_unblock(),
        )

        assert r2.status_code == 200
        assert r3_1.status_code == 200
        assert r3_2.status_code == 200
        assert r3_1.json() == r3_2.json()
        assert r3_bad.status_code == 409
        assert r3_bad.json() == {"error": "PAYLOAD_MISMATCH"}
        assert recorder.executed_order == [("S-DUPP", 1), ("S-DUPP", 2), ("S-DUPP", 3)]

        async with seq_db() as db:
            ev_count = (
                await db.execute(
                    select(func.count()).select_from(EventModel).where(EventModel.session_id == "S-DUPP")
                )
            ).scalar_one()
            assert ev_count == 3


@pytest.mark.asyncio
async def test_two_sessions_do_not_block_each_other(
    seq_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_session_factory] = lambda: seq_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=_session_start("S-WAIT", gap_timeout_ms=400))).status_code == 200
        assert (await client.post("/decide", json=_session_start("S-FAST", gap_timeout_ms=400))).status_code == 200

        fast_elapsed: float = 0.0

        async def _run_fast_session() -> Any:
            nonlocal fast_elapsed
            t0 = time.monotonic()
            res = await client.post("/decide", json=_login("S-FAST", seq=2, ts_minute=32))
            fast_elapsed = time.monotonic() - t0
            return res

        # S-WAIT is stalled waiting 400ms on missing seq 2, while S-FAST sends seq 2
        r_wait, r_fast = await asyncio.gather(
            client.post("/decide", json=_login("S-WAIT", seq=3, ts_minute=35)),
            _run_fast_session(),
        )
        assert r_wait.status_code == 200
        assert r_fast.status_code == 200
        assert fast_elapsed < 0.2  # S-FAST finished immediately, unblocked by S-WAIT


@pytest.mark.asyncio
async def test_session_end_arrives_before_preceding_event(
    seq_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    recorder = RecordingSequenceCoordinator()
    app.state.sequence_coordinator = recorder
    app.dependency_overrides[get_db_session_factory] = lambda: seq_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=_session_start("S-END", gap_timeout_ms=500))).status_code == 200

        async def _send_seq2_delayed() -> Any:
            await asyncio.sleep(0.05)
            return await client.post("/decide", json=_login("S-END", seq=2, ts_minute=35))

        r_end, r2 = await asyncio.gather(
            client.post("/decide", json=_session_end("S-END", seq=3)),
            _send_seq2_delayed(),
        )
        assert r2.status_code == 200
        assert r_end.status_code == 200
        assert recorder.executed_order == [("S-END", 1), ("S-END", 2), ("S-END", 3)]


@pytest.mark.asyncio
async def test_invalid_request_does_not_consume_seq_while_next_seq_waits(
    seq_db: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()
    recorder = RecordingSequenceCoordinator()
    app.state.sequence_coordinator = recorder
    app.dependency_overrides[get_db_session_factory] = lambda: seq_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.post("/decide", json=_session_start("S-INV", gap_timeout_ms=500))).status_code == 200

        bad_seq2 = _login("S-INV", seq=2, ts_minute=35)
        bad_seq2.pop("device_id")  # MISSING_FIELD (400)

        async def _send_bad_then_valid_seq2() -> tuple[Any, Any]:
            await asyncio.sleep(0.04)
            r_bad = await client.post("/decide", json=bad_seq2)
            await asyncio.sleep(0.04)
            r_ok = await client.post("/decide", json=_login("S-INV", seq=2, ts_minute=35))
            return r_bad, r_ok

        r3, (r2_bad, r2_ok) = await asyncio.gather(
            client.post("/decide", json=_sim_swap("S-INV", seq=3, ts_minute=40)),
            _send_bad_then_valid_seq2(),
        )

        assert r2_bad.status_code == 400
        assert r2_bad.json() == {"error": "MISSING_FIELD"}
        assert r2_ok.status_code == 200
        assert r3.status_code == 200
        assert recorder.executed_order == [("S-INV", 1), ("S-INV", 2), ("S-INV", 3)]
