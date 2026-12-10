# Night Watch — Independent QA & Code Audit Report

**Auditor Role:** Independent Senior QA Engineer & Backend Code Auditor
**Audit Date:** 2026-12-10
**Repository:** `c:\Users\HP\Desktop\ruet`

---

## 1. Bugs Discovered & Fixed

| ID | Severity | Location | Root Cause | Fix Implemented | Regression Test |
|---|---|---|---|---|---|
| **QA-01** | **CRITICAL** | `app/engine/sequencer.py` (`_drain_ready_events`) | `queue.draining = True` was only cleared on normal loop exit; any abnormal exit or task cancellation left `queue.draining = True` permanently, deadlocking all subsequent events for that `session_id`. | Wrapped `_drain_ready_events` in `try ... except BaseException` resetting `queue.draining = False`, `executing_seq = None`, and `executing_entry = None`. | Verified across `test_sequencing.py` & `test_campaign_properties_and_load.py`. |
| **QA-02** | **HIGH** | `app/engine/rule_compiler/phrase_mapper.py` (`_try_idiomatic_clause`) | Natural-English event-type clauses such as `"it's a card payment"` or `"this event is an MFS cash-out"` (using official plain names from `Rule Language §2`) failed compilation with `422 COMPILATION_FAILED` instead of compiling to `{"fact": "event.type", "op": "eq", "value": ...}`. | Added exact plain-name event-type matcher mapping `"it is / it's / this event is / the event is a/an <plain_name>"` to `event.type` across all 12 official event types. | `test_qa_adversarial.py::test_qa_event_type_natural_english_compilation` |
| **QA-03** | **MEDIUM** | `app/services/session_service.py` (`_handle_session_start`) | `sessions.night_start` and `sessions.night_end` were persisted with raw `+06:00` offset while `events.ts` was normalized to UTC via `ensure_utc()`, risking inconsistent naive/aware comparisons across SQL dialects. | Normalized `night_start` and `night_end` via `ensure_utc(parse_bst_timestamp(...))`. | Full session & Night 0 test suites (`100 passed`). |

*(No double-debit bugs, no duplicate hold creations, no `bool`/`int` coercion bugs, no floating-point money math, no async-blocking calls, no hardcoded Night 0 answers, and no placeholder business logic were found in production code.)*

---

## 2. Independent Verification Checklist (20 Official Areas)

| # | Area | Status | Evidence |
|---|---|---|---|
| 1 | Every official event type (15) | **VERIFIED** | `test_validation.py` (all 15 parametrized) |
| 2 | Required fields & validation rules | **VERIFIED** | `test_validation.py` (55 tests incl. strict types, BST `+06:00`, `memo`, `first_seen`) |
| 3 | Every historical feature (49 `f.*`) | **VERIFIED** | `test_features.py` (all 49 + exact `[t-W, t]` & `t-W-1s` boundaries + missing keys) |
| 4 | Every built-in fact (8) | **VERIFIED** | `test_features.py` (all 8 incl. Dhaka hour 0, `avg_monthly_out=0`, `first_seen_days`) |
| 5 | Every operator (10) | **VERIFIED** | `test_rule_evaluator.py` (strict `bool != int`, 64-bit ints, Unicode NFC `contains_any`) |
| 6 | Logical conditions (`all`/`any`/`not`) | **VERIFIED** | `test_rule_evaluator.py`, `test_rule_compiler.py` (nested depth ≤ 5, empty groups) |
| 7 | Natural-language rule conventions (§1.7) | **VERIFIED (with limitation §4)** | `test_rule_compiler.py`, `test_qa_adversarial.py` (Night 0 `R-1`/`R-2`, Bangla, overrides, `event.type`) |
| 8 | Rule priority & `stop` behavior | **VERIFIED** | `test_rule_compiler.py`, `test_rule_evaluator.py` (`priority ASC`, code-point `id ASC`) |
| 9 | Session isolation | **VERIFIED** | `test_session_idempotency.py`, `test_campaign_properties_and_load.py` (5 parallel nights) |
| 10 | Idempotency (`200`, `422`, `409`) | **VERIFIED** | `test_session_idempotency.py`, `test_campaign_properties_and_load.py` (canonical JSON, 10x concurrent dupes) |
| 11 | Out-of-order delivery | **VERIFIED** | `test_sequencing.py`, Night 0 `[4, 3]` OOO wave |
| 12 | Gap timeout & late arrivals (`STALE_SEQ`) | **VERIFIED** | `test_sequencing.py` (skip after `gap_timeout_ms`, `409 STALE_SEQ` on late copy) |
| 13 | Banking ledger (`posted - reserved`) | **VERIFIED** | `test_ledger.py`, `test_campaign_properties_and_load.py` (property invariant after every event) |
| 14 | Holds & analyst verdicts | **VERIFIED** | `test_ledger.py`, `test_qa_adversarial.py` (`FRAUD` release + `confirmed_fraud`, `LEGIT` capture, future/non-money no-op) |
| 15 | Freeze behavior | **VERIFIED** | `test_ledger.py`, `test_decision_pipeline.py` (blocks money-out, allows money-in) |
| 16 | Analyst capacity | **VERIFIED** | `test_ledger.py`, `test_decision_pipeline.py` (Dhaka hour bucket, no replenish, `matched_rules` preserved) |
| 17 | Internal transfers | **VERIFIED** | `test_ledger.py`, `test_qa_adversarial.py` (atomic debit/credit, deferred on `HOLD`, self-transfer safe) |
| 18 | Response schemas | **VERIFIED** | `test_decision_pipeline.py`, `test_campaign_properties_and_load.py` (7/7 Night 0 exact match) |
| 19 | All error codes (`400`/`409`/`422`/`500`) | **VERIFIED** | `test_validation.py`, `test_session_idempotency.py`, `test_qa_adversarial.py` (no stack trace leak) |
| 20 | Runtime & deployment reliability | **PARTIALLY VERIFIED** | `Dockerfile`, `docker-compose.yml`, `config.py` audited & unit-tested; live PostgreSQL/Docker run pending target host |

---

## 3. Actual Test Execution Results

**Command:**
```bash
.venv\Scripts\pytest.exe -v -k "not (test_database_connects_successfully or test_health_endpoint_returns_ok or test_alembic_migration_runs_head)"
```

- **Executed:** **100 PASSED, 0 FAILED** (`6.76s`) across 10 test modules (`test_campaign_properties_and_load.py`, `test_decision_pipeline.py`, `test_features.py`, `test_health.py`, `test_ledger.py`, `test_qa_adversarial.py`, `test_rule_compiler.py`, `test_rule_evaluator.py`, `test_sequencing.py`, `test_session_idempotency.py`, `test_validation.py`).
- **Not Executed (3 tests in `app/tests/test_health.py`):** `test_database_connects_successfully`, `test_health_endpoint_returns_ok`, and `test_alembic_migration_runs_head` require a live PostgreSQL instance (neither Docker Desktop nor local PostgreSQL is installed on this Windows host). **Not marked passed.**

---

## 4. Remaining Limitations

1. **Free-Form Natural-Language Coverage on Hidden Nights:** Although `phrase_mapper.py` and `parser.py` cover all 8 built-in facts, all 49 `f.*` features, all 36 `event.*` fields, all 12 event-type plain names, and §1.7 conventions, hidden nights may use novel English phrasing variations not seen in Night 0. Unsupported phrasing fails cleanly with `422 COMPILATION_FAILED` rather than silently mis-compiling.
2. **Single-Worker Process Model:** `SequenceCoordinator` holds per-session OOO waiters and gap timers in process memory, requiring `--workers 1` and 1 container replica (explicitly enforced in `Dockerfile` and `docker-compose.yml`).
3. **Live PostgreSQL & Docker Smoke Test Pending:** Must be executed against PostgreSQL 16 (via `docker compose up --build` or managed Postgres) before final submission.

---

## 5. Unresolved Organizer Questions

Documented in detail in `docs/SPECIFICATION_AMBIGUITIES.md`:
1. **Conflicting Multi-Match Decisions (`stop: false`):** Official docs do not specify whether `DECLINE > HOLD > APPROVE` severity precedence (currently isolated in `app/engine/outcome_resolver.py`), first-match, or last-match governs conflicting decisions across multiple matched rules.
2. **`reason_codes` Deduplication & `NONE` Filtering:** Unspecified whether duplicate reason codes from multiple matched rules are deduplicated and whether `NONE` is dropped when a fraud reason is present.
3. **Response `facts` After `stop: true` Short-Circuit:** Confirm whether facts read exclusively by enabled rules *after* a matching `stop: true` rule must still be emitted in `facts` (currently emitted per literal reading of §8.2).
4. **Multi-Slot Gap Timeout:** Confirm whether multiple consecutive dropped sequences (`seq 2` and `seq 3` both missing while `seq 4` arrives) share one `1500 ms` gap timer (current implementation) or wait `1500 ms` per missing slot.
