import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.canonical_json import canonicalize_payload
from app.core.exceptions import (
    CompilationFailedError,
    ErrorCode,
    PayloadMismatchError,
    StaleSeqError,
    UnknownSessionError,
)
from app.core.time_utils import ensure_utc, parse_bst_timestamp
from app.engine.rule_compiler import compile_ruleset_to_dicts
from app.models.entities import AccountModel, RulesetModel, SessionModel
from app.repositories.session_repository import SessionRepository
from app.schemas.events import (
    MONEY_EVENT_TYPES,
    AnalystVerdictEvent,
    NightWatchEvent,
    RulesetConfig,
    RulesUpdateEvent,
    SessionStartEvent,
)
from app.services.decision_pipeline import DecisionPipeline
from app.services.event_validator import EventValidator
from app.services.ledger_service import LedgerService

ACK_RESPONSE: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}

RulesetCompilerFn = Callable[[RulesetConfig], list[dict[str, Any]]]


@dataclass(frozen=True)
class ProcessResult:
    """Result of processing a single /decide event."""

    status_code: int
    body: dict[str, Any]


class SessionLockRegistry:
    """Per-session asyncio locks so different nights run concurrently while each night is serialized."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def get_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock


_global_lock_registry = SessionLockRegistry()


def get_session_lock_registry() -> SessionLockRegistry:
    return _global_lock_registry


class SessionService:
    """Atomic session lifecycle management and strict idempotency enforcement."""

    def __init__(
        self,
        db_session: AsyncSession,
        validator: EventValidator,
        lock_registry: SessionLockRegistry | None = None,
        ruleset_compiler: RulesetCompilerFn | None = None,
    ) -> None:
        self._db = db_session
        self._repo = SessionRepository(db_session)
        self._ledger = LedgerService(db_session)
        self._pipeline = DecisionPipeline(db_session=db_session, ledger=self._ledger)
        self._validator = validator
        self._lock_registry = lock_registry or get_session_lock_registry()
        self._compiler = ruleset_compiler or compile_ruleset_to_dicts

    async def process_event(
        self,
        raw_payload: dict[str, Any],
        event: NightWatchEvent,
    ) -> ProcessResult:
        """Process a validated event atomically with strict idempotency and session isolation."""
        canonical_payload, payload_hash = canonicalize_payload(raw_payload)
        session_lock = self._lock_registry.get_lock(event.session_id)

        async with session_lock:
            try:
                return await self._process_under_lock(
                    raw_payload=raw_payload,
                    event=event,
                    canonical_payload=canonical_payload,
                    payload_hash=payload_hash,
                )
            except IntegrityError:
                await self._db.rollback()
                cached = await self._repo.get_cached_response(event.session_id, event.seq)
                if cached is not None:
                    return self._resolve_cached_response(
                        cached.canonical_payload,
                        cached.payload_hash,
                        cached.http_status,
                        cached.response_body,
                        canonical_payload,
                        payload_hash,
                    )
                raise

    async def _process_under_lock(
        self,
        *,
        raw_payload: dict[str, Any],
        event: NightWatchEvent,
        canonical_payload: str,
        payload_hash: str,
    ) -> ProcessResult:
        # 1. Idempotency check first: return exact cached response or 409 PAYLOAD_MISMATCH
        cached = await self._repo.get_cached_response(event.session_id, event.seq)
        if cached is not None:
            return self._resolve_cached_response(
                cached.canonical_payload,
                cached.payload_hash,
                cached.http_status,
                cached.response_body,
                canonical_payload,
                payload_hash,
            )

        # 2. SESSION_START initializes an isolated simulated night
        if isinstance(event, SessionStartEvent):
            return await self._handle_session_start(
                raw_payload=raw_payload,
                event=event,
                canonical_payload=canonical_payload,
                payload_hash=payload_hash,
            )

        # 3. All other events require an initialized session
        session_row = await self._repo.get_session(event.session_id, for_update=True)
        if session_row is None:
            raise UnknownSessionError(f"Unknown session: {event.session_id}")

        # 4. Validate account membership before mutating any state (400 does not consume seq)
        known_accounts = await self._repo.get_account_ids(event.session_id)
        self._validator.validate_session_and_accounts(event, known_accounts)

        # 5. Stale sequence check (skipped seq not in cache and earlier than next_expected_seq)
        if event.seq < session_row.next_expected_seq:
            raise StaleSeqError(
                f"Sequence {event.seq} is stale; next_expected_seq={session_row.next_expected_seq}"
            )

        # 6. RULES_UPDATE handling (including 422 COMPILATION_FAILED caching)
        if isinstance(event, RulesUpdateEvent):
            return await self._handle_rules_update(
                session_row=session_row,
                raw_payload=raw_payload,
                event=event,
                canonical_payload=canonical_payload,
                payload_hash=payload_hash,
            )

        # 7. ANALYST_VERDICT handling
        if isinstance(event, AnalystVerdictEvent):
            await self._ledger.apply_analyst_verdict(
                session_id=event.session_id,
                verdict_seq=event.seq,
                ref_seq=event.ref_seq,
                verdict=event.verdict,
            )
            response_body = dict(ACK_RESPONSE)
            await self._repo.record_event(event, raw_payload, decision="ACK")
            session_row.next_expected_seq = event.seq + 1
            await self._repo.save_cached_response(
                session_id=event.session_id,
                seq=event.seq,
                canonical_payload=canonical_payload,
                payload_hash=payload_hash,
                http_status=200,
                response_body=response_body,
            )
            await self._db.commit()
            return ProcessResult(status_code=200, body=response_body)

        # 8. Money events (Steps 1–7 via DecisionPipeline)
        if event.type in MONEY_EVENT_TYPES:
            response_body = await self._pipeline.execute_money_event(
                session_row=session_row,
                raw_payload=raw_payload,
                event=event,
            )
            await self._repo.record_event(
                event, raw_payload, decision=response_body["decision"]
            )
            session_row.next_expected_seq = event.seq + 1
            await self._repo.save_cached_response(
                session_id=event.session_id,
                seq=event.seq,
                canonical_payload=canonical_payload,
                payload_hash=payload_hash,
                http_status=200,
                response_body=response_body,
            )
            await self._db.commit()
            return ProcessResult(status_code=200, body=response_body)

        # 9. Non-money events (LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET, BENEFICIARY_ADD, SESSION_END)
        response_body = dict(ACK_RESPONSE)
        await self._repo.record_event(event, raw_payload, decision="ACK")
        session_row.next_expected_seq = event.seq + 1
        await self._repo.save_cached_response(
            session_id=event.session_id,
            seq=event.seq,
            canonical_payload=canonical_payload,
            payload_hash=payload_hash,
            http_status=200,
            response_body=response_body,
        )
        await self._db.commit()
        return ProcessResult(status_code=200, body=response_body)

    async def _handle_session_start(
        self,
        *,
        raw_payload: dict[str, Any],
        event: SessionStartEvent,
        canonical_payload: str,
        payload_hash: str,
    ) -> ProcessResult:
        existing = await self._repo.get_session(event.session_id, for_update=True)
        if existing is not None:
            if event.seq < existing.next_expected_seq:
                raise StaleSeqError(f"Sequence {event.seq} is stale for session {event.session_id}")
            raise PayloadMismatchError(f"Session {event.session_id} already started")

        cfg = event.config
        session_row = SessionModel(
            session_id=event.session_id,
            night_start=ensure_utc(parse_bst_timestamp(cfg.night_start)),
            night_end=ensure_utc(parse_bst_timestamp(cfg.night_end)),
            hold_capacity_per_hour=cfg.hold_capacity_per_hour,
            gap_timeout_ms=cfg.gap_timeout_ms,
            next_expected_seq=event.seq + 1,
            active_ruleset_id=None,
            default_decision=cfg.rules.default.decision,
            default_reason=cfg.rules.default.reason,
        )
        await self._repo.create_session(session_row)

        account_models = [
            AccountModel(
                session_id=event.session_id,
                account_id=acct.account_id,
                customer_id=acct.customer_id,
                opening_balance=acct.balance,
                posted_balance=acct.balance,
                reserved_balance=0,
                is_frozen=False,
            )
            for acct in cfg.accounts
        ]
        await self._repo.add_accounts(account_models)

        try:
            compiled = self._compiler(cfg.rules)
        except CompilationFailedError:
            error_body = {"error": ErrorCode.COMPILATION_FAILED.value}
            await self._repo.save_cached_response(
                session_id=event.session_id,
                seq=event.seq,
                canonical_payload=canonical_payload,
                payload_hash=payload_hash,
                http_status=422,
                response_body=error_body,
            )
            await self._db.commit()
            return ProcessResult(status_code=422, body=error_body)

        ruleset_row = await self._repo.create_ruleset(
            RulesetModel(
                session_id=event.session_id,
                activated_at_seq=event.seq,
                version=cfg.rules.version,
                default_decision=cfg.rules.default.decision,
                default_reason=cfg.rules.default.reason,
                raw_rules=[r.model_dump() for r in cfg.rules.rules],
                compiled_rules=compiled,
            )
        )
        session_row.active_ruleset_id = ruleset_row.id

        response_body = dict(ACK_RESPONSE)
        await self._repo.record_event(event, raw_payload, decision="ACK")
        await self._repo.save_cached_response(
            session_id=event.session_id,
            seq=event.seq,
            canonical_payload=canonical_payload,
            payload_hash=payload_hash,
            http_status=200,
            response_body=response_body,
        )
        await self._db.commit()
        return ProcessResult(status_code=200, body=response_body)

    async def _handle_rules_update(
        self,
        *,
        session_row: SessionModel,
        raw_payload: dict[str, Any],
        event: RulesUpdateEvent,
        canonical_payload: str,
        payload_hash: str,
    ) -> ProcessResult:
        try:
            compiled = self._compiler(event.rules)
        except CompilationFailedError:
            # Rule Language §1.8: keep previous ruleset, consume seq, cache 422
            error_body = {"error": ErrorCode.COMPILATION_FAILED.value}
            session_row.next_expected_seq = event.seq + 1
            await self._repo.save_cached_response(
                session_id=event.session_id,
                seq=event.seq,
                canonical_payload=canonical_payload,
                payload_hash=payload_hash,
                http_status=422,
                response_body=error_body,
            )
            await self._db.commit()
            return ProcessResult(status_code=422, body=error_body)

        ruleset_row = await self._repo.create_ruleset(
            RulesetModel(
                session_id=event.session_id,
                activated_at_seq=event.seq,
                version=event.rules.version,
                default_decision=event.rules.default.decision,
                default_reason=event.rules.default.reason,
                raw_rules=[r.model_dump() for r in event.rules.rules],
                compiled_rules=compiled,
            )
        )
        session_row.active_ruleset_id = ruleset_row.id
        session_row.default_decision = event.rules.default.decision
        session_row.default_reason = event.rules.default.reason
        session_row.next_expected_seq = event.seq + 1

        response_body = dict(ACK_RESPONSE)
        await self._repo.record_event(event, raw_payload, decision="ACK")
        await self._repo.save_cached_response(
            session_id=event.session_id,
            seq=event.seq,
            canonical_payload=canonical_payload,
            payload_hash=payload_hash,
            http_status=200,
            response_body=response_body,
        )
        await self._db.commit()
        return ProcessResult(status_code=200, body=response_body)

    @staticmethod
    def _resolve_cached_response(
        stored_canonical: str,
        stored_hash: str,
        stored_status: int,
        stored_body: dict[str, Any],
        incoming_canonical: str,
        incoming_hash: str,
    ) -> ProcessResult:
        if stored_hash == incoming_hash and stored_canonical == incoming_canonical:
            return ProcessResult(status_code=stored_status, body=stored_body)
        raise PayloadMismatchError("Duplicate seq arrived with a different payload")
