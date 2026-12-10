import asyncio
from dataclasses import dataclass, field
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.canonical_json import canonicalize_payload
from app.core.exceptions import (
    PayloadMismatchError,
    StaleSeqError,
    UnknownSessionError,
)
from app.repositories.session_repository import SessionRepository
from app.schemas.events import NightWatchEvent, SessionStartEvent
from app.services.event_validator import EventValidator
from app.services.session_service import (
    ProcessResult,
    RulesetCompilerFn,
    SessionLockRegistry,
    SessionService,
)

logger = logging.getLogger(__name__)


@dataclass
class _PendingEntry:
    """One unique (session_id, seq) waiting to be executed in order."""

    seq: int
    raw_payload: dict[str, Any]
    event: NightWatchEvent
    canonical_payload: str
    payload_hash: str
    waiters: list[asyncio.Future[ProcessResult]] = field(default_factory=list)


@dataclass
class _SessionQueue:
    """In-memory per-session sequencing state.

    Single-process assumption: Night Watch deploys with Uvicorn `--workers 1`
    so all coroutines for a session share this asyncio.Condition without
    requiring distributed coordination.
    """

    session_id: str
    next_expected_seq: int
    gap_timeout_ms: int
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    pending: dict[int, _PendingEntry] = field(default_factory=dict)
    executing_seq: int | None = None
    executing_entry: _PendingEntry | None = None
    draining: bool = False
    gap_timer_task: asyncio.Task[None] | None = None
    gap_timer_target_seq: int | None = None


class SequenceCoordinator:
    """Asynchronous per-session out-of-order sequencer and gap-timeout coordinator.

    Guarantees:
    - Events within a session are processed strictly in ascending `seq` order
      (never by arrival order or `received_at`).
    - No database connection, transaction, or row lock is held while waiting
      for a missing sequence number.
    - Concurrent identical requests for a pending or in-flight `seq` share one
      execution and receive the exact same result; mismatched payloads get
      HTTP 409 PAYLOAD_MISMATCH immediately.
    - Missing sequences time out after `config.gap_timeout_ms` and are skipped;
      later arrivals for skipped sequences receive HTTP 409 STALE_SEQ.
    - Independent sessions run completely concurrently without blocking each other.
    """

    def __init__(
        self,
        ruleset_compiler: RulesetCompilerFn | None = None,
    ) -> None:
        self._queues: dict[str, _SessionQueue] = {}
        self._queues_guard = asyncio.Lock()
        self._lock_registry = SessionLockRegistry()
        self._compiler = ruleset_compiler

    async def handle_event(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        validator: EventValidator,
        raw_payload: dict[str, Any],
        event: NightWatchEvent,
    ) -> ProcessResult:
        """Coordinate sequencing and execute an already schema-validated event."""
        canonical_payload, payload_hash = canonicalize_payload(raw_payload)

        # 1. Fast read-only pre-check (short-lived DB session, released before any wait)
        precheck_result, db_next_seq, db_gap_ms = await self._precheck(
            session_factory=session_factory,
            validator=validator,
            event=event,
            canonical_payload=canonical_payload,
            payload_hash=payload_hash,
        )
        if precheck_result is not None:
            return precheck_result

        # 2. SESSION_START initializes the session and its in-memory queue
        if isinstance(event, SessionStartEvent):
            result = await self._execute_single_event(
                session_factory=session_factory,
                validator=validator,
                raw_payload=raw_payload,
                event=event,
            )
            async with self._queues_guard:
                if event.session_id not in self._queues:
                    self._queues[event.session_id] = _SessionQueue(
                        session_id=event.session_id,
                        next_expected_seq=event.seq + 1,
                        gap_timeout_ms=event.config.gap_timeout_ms,
                    )
            return result

        # 3. Acquire or lazily hydrate per-session queue from DB state
        assert db_next_seq is not None and db_gap_ms is not None
        queue = await self._get_or_create_queue(
            session_id=event.session_id,
            next_expected_seq=db_next_seq,
            gap_timeout_ms=db_gap_ms,
        )

        loop = asyncio.get_running_loop()
        future: asyncio.Future[ProcessResult] = loop.create_future()
        should_start_drain = False
        attached_to_existing = False
        need_stale_recheck = False

        async with queue.cond:
            # 3a. Check if seq is currently executing (concurrent duplicate in flight)
            if queue.executing_seq == event.seq and queue.executing_entry is not None:
                self._attach_waiter_or_mismatch(
                    queue.executing_entry, canonical_payload, payload_hash, future
                )
                attached_to_existing = True
            # 3b. Check if seq is already buffered in pending (concurrent duplicate while waiting)
            elif event.seq in queue.pending:
                self._attach_waiter_or_mismatch(
                    queue.pending[event.seq], canonical_payload, payload_hash, future
                )
                attached_to_existing = True
            # 3c. Check if seq is earlier than watermark (already processed or skipped)
            elif event.seq < queue.next_expected_seq:
                need_stale_recheck = True
            # 3d. Buffer this new sequence entry
            else:
                entry = _PendingEntry(
                    seq=event.seq,
                    raw_payload=raw_payload,
                    event=event,
                    canonical_payload=canonical_payload,
                    payload_hash=payload_hash,
                    waiters=[future],
                )
                queue.pending[event.seq] = entry

                if event.seq == queue.next_expected_seq:
                    self._cancel_gap_timer_locked(queue)
                    if not queue.draining:
                        queue.draining = True
                        should_start_drain = True
                elif not queue.draining:
                    self._ensure_gap_timer_locked(
                        queue=queue,
                        session_factory=session_factory,
                        validator=validator,
                    )

        if attached_to_existing:
            return await future

        if need_stale_recheck:
            cached_res = await self._check_db_cache_only(
                session_factory=session_factory,
                session_id=event.session_id,
                seq=event.seq,
                canonical_payload=canonical_payload,
                payload_hash=payload_hash,
            )
            if cached_res is not None:
                return cached_res
            raise StaleSeqError(
                f"Sequence {event.seq} is stale; next_expected_seq={queue.next_expected_seq}"
            )

        if should_start_drain:
            asyncio.create_task(
                self._drain_ready_events(
                    queue=queue,
                    session_factory=session_factory,
                    validator=validator,
                )
            )

        return await future

    async def _precheck(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        validator: EventValidator,
        event: NightWatchEvent,
        canonical_payload: str,
        payload_hash: str,
    ) -> tuple[ProcessResult | None, int | None, int | None]:
        """Short-lived read-only DB check before entering the in-memory sequencer."""
        async with session_factory() as db:
            repo = SessionRepository(db)
            cached = await repo.get_cached_response(event.session_id, event.seq)
            if cached is not None:
                if (
                    cached.payload_hash == payload_hash
                    and cached.canonical_payload == canonical_payload
                ):
                    return (
                        ProcessResult(status_code=cached.http_status, body=cached.response_body),
                        None,
                        None,
                    )
                raise PayloadMismatchError("Duplicate seq arrived with a different payload")

            if isinstance(event, SessionStartEvent):
                return None, None, None

            session_row = await repo.get_session(event.session_id, for_update=False)
            if session_row is None:
                raise UnknownSessionError(f"Unknown session: {event.session_id}")

            known_accounts = await repo.get_account_ids(event.session_id)
            validator.validate_session_and_accounts(event, known_accounts)
            return None, session_row.next_expected_seq, session_row.gap_timeout_ms

    async def _check_db_cache_only(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        session_id: str,
        seq: int,
        canonical_payload: str,
        payload_hash: str,
    ) -> ProcessResult | None:
        async with session_factory() as db:
            repo = SessionRepository(db)
            cached = await repo.get_cached_response(session_id, seq)
            if cached is None:
                return None
            if (
                cached.payload_hash == payload_hash
                and cached.canonical_payload == canonical_payload
            ):
                return ProcessResult(status_code=cached.http_status, body=cached.response_body)
            raise PayloadMismatchError("Duplicate seq arrived with a different payload")

    async def _get_or_create_queue(
        self,
        *,
        session_id: str,
        next_expected_seq: int,
        gap_timeout_ms: int,
    ) -> _SessionQueue:
        async with self._queues_guard:
            queue = self._queues.get(session_id)
            if queue is None:
                queue = _SessionQueue(
                    session_id=session_id,
                    next_expected_seq=next_expected_seq,
                    gap_timeout_ms=gap_timeout_ms,
                )
                self._queues[session_id] = queue
            return queue

    @staticmethod
    def _attach_waiter_or_mismatch(
        existing: _PendingEntry,
        canonical_payload: str,
        payload_hash: str,
        future: asyncio.Future[ProcessResult],
    ) -> None:
        if existing.payload_hash == payload_hash and existing.canonical_payload == canonical_payload:
            existing.waiters.append(future)
            return
        raise PayloadMismatchError("Duplicate seq arrived with a different payload")

    def _cancel_gap_timer_locked(self, queue: _SessionQueue) -> None:
        if queue.gap_timer_task is not None and not queue.gap_timer_task.done():
            queue.gap_timer_task.cancel()
        queue.gap_timer_task = None
        queue.gap_timer_target_seq = None

    def _ensure_gap_timer_locked(
        self,
        *,
        queue: _SessionQueue,
        session_factory: async_sessionmaker[AsyncSession],
        validator: EventValidator,
    ) -> None:
        target_seq = queue.next_expected_seq
        if (
            queue.gap_timer_task is not None
            and not queue.gap_timer_task.done()
            and queue.gap_timer_target_seq == target_seq
        ):
            return

        self._cancel_gap_timer_locked(queue)
        queue.gap_timer_target_seq = target_seq
        queue.gap_timer_task = asyncio.create_task(
            self._gap_timeout_worker(
                queue=queue,
                target_seq=target_seq,
                timeout_seconds=queue.gap_timeout_ms / 1000.0,
                session_factory=session_factory,
                validator=validator,
            )
        )

    async def _gap_timeout_worker(
        self,
        *,
        queue: _SessionQueue,
        target_seq: int,
        timeout_seconds: float,
        session_factory: async_sessionmaker[AsyncSession],
        validator: EventValidator,
    ) -> None:
        try:
            await asyncio.sleep(timeout_seconds)
        except asyncio.CancelledError:
            return

        should_start_drain = False
        async with queue.cond:
            if (
                queue.next_expected_seq == target_seq
                and not queue.draining
                and queue.pending
                and target_seq not in queue.pending
            ):
                next_available = min(queue.pending.keys())
                logger.info(
                    "Gap timeout expired; skipping missing sequence(s)",
                    extra={
                        "session_id": queue.session_id,
                        "skipped_from_seq": target_seq,
                        "advancing_to_seq": next_available,
                    },
                )
                queue.next_expected_seq = next_available
                queue.gap_timer_task = None
                queue.gap_timer_target_seq = None
                queue.draining = True
                should_start_drain = True

        if should_start_drain:
            await self._drain_ready_events(
                queue=queue,
                session_factory=session_factory,
                validator=validator,
            )

    async def _drain_ready_events(
        self,
        *,
        queue: _SessionQueue,
        session_factory: async_sessionmaker[AsyncSession],
        validator: EventValidator,
    ) -> None:
        """Process all contiguous ready sequences in strict ascending order."""
        try:
            while True:
                async with queue.cond:
                    if queue.next_expected_seq not in queue.pending:
                        queue.draining = False
                        if queue.pending:
                            self._ensure_gap_timer_locked(
                                queue=queue,
                                session_factory=session_factory,
                                validator=validator,
                            )
                        return

                    self._cancel_gap_timer_locked(queue)
                    seq = queue.next_expected_seq
                    entry = queue.pending.pop(seq)
                    queue.executing_seq = seq
                    queue.executing_entry = entry

                # Execute DB transaction completely outside queue.cond
                result: ProcessResult | None = None
                error: Exception | None = None
                try:
                    result = await self._execute_single_event(
                        session_factory=session_factory,
                        validator=validator,
                        raw_payload=entry.raw_payload,
                        event=entry.event,
                    )
                except Exception as exc:
                    error = exc

                async with queue.cond:
                    queue.executing_seq = None
                    queue.executing_entry = None
                    if error is None and result is not None:
                        queue.next_expected_seq = seq + 1
                        for fut in entry.waiters:
                            if not fut.done():
                                fut.set_result(result)
                    else:
                        assert error is not None
                        for fut in entry.waiters:
                            if not fut.done():
                                fut.set_exception(error)
        except BaseException:
            # Guarantee draining flag is never left permanently True on abnormal exit
            async with queue.cond:
                queue.draining = False
                queue.executing_seq = None
                queue.executing_entry = None
            raise

    async def _execute_single_event(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        validator: EventValidator,
        raw_payload: dict[str, Any],
        event: NightWatchEvent,
    ) -> ProcessResult:
        """Open a fresh short-lived AsyncSession to commit one event atomically."""
        async with session_factory() as db:
            service = SessionService(
                db_session=db,
                validator=validator,
                lock_registry=self._lock_registry,
                ruleset_compiler=self._compiler,
            )
            return await service.process_event(raw_payload=raw_payload, event=event)


_global_sequence_coordinator = SequenceCoordinator()


def get_sequence_coordinator() -> SequenceCoordinator:
    """Return process-wide SequenceCoordinator (single-worker deployment)."""
    return _global_sequence_coordinator
