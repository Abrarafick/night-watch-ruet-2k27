# Night Watch — Phased Implementation Roadmap

Each phase is small, self-contained, and independently testable before moving to the next. No phase assumes passing `Night_Watch_Night_0.json` alone is sufficient; every phase includes dedicated edge-case unit and integration tests.

---

## Phase 02 — Project Scaffolding, Docker & Database Layer

- **Objective:** Set up Python 3.13 + FastAPI + SQLAlchemy 2.0 + PostgreSQL + Docker Compose + Pytest harness and implement the complete PostgreSQL schema.
- **Files to Create:**
  - `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `.env.example`
  - `app/config.py`, `app/main.py` (with `GET /health`)
  - `app/db/session.py`, `app/db/models.py` (all 8 tables + indexes)
  - `app/utils/time_utils.py` (strict BST `+06:00` parsing, Dhaka hour bucket, Dhaka calendar days)
  - `tests/conftest.py`, `tests/test_health_and_db.py`
- **Dependencies:** Phase 01 (this blueprint).
- **Expected Behavior:** `GET /health` returns `200 {"status":"ok"}`; PostgreSQL tables initialize cleanly with all PKs, FKs, unique constraints, and indexes.
- **Acceptance Criteria:**
  - `docker compose up` starts Postgres + FastAPI cleanly.
  - All 8 tables created with `BIGINT` for amounts/balances/seq.
  - `pytest tests/test_health_and_db.py` passes.
- **Test Cases:** Health check returns `{"status":"ok"}`; DB session creation, cascade isolation, >32-bit `BIGINT` storage, Dhaka timestamp parsing & hour bucketing.

---

## Phase 03 — Strict Event Validation & Error Mapping

- **Objective:** Implement stateless request parsing and strict validation for all 15 event types and all `400` error codes.
- **Files to Create:**
  - `app/schemas/events.py` (strict JSON type & schema validator for all 15 types + nested blocks)
  - `app/schemas/responses.py` (canonical `200` and error response builders)
  - `tests/test_validation.py`
- **Dependencies:** Phase 02.
- **Expected Behavior:** Invalid JSON → `400 MALFORMED_JSON`; missing/null required fields → `400 MISSING_FIELD`; wrong types/enums/non-positive amounts/bad timestamps → `400 INVALID_FIELD`; unknown type → `400 UNKNOWN_TYPE`; unlisted extra fields silently ignored.
- **Acceptance Criteria:** Zero type coercion (`"100"` rejected as `int`, `True` rejected as `int`), `memo` optional/nullable, `counterparty.first_seen` key required & value nullable.
- **Test Cases:** Every `400` error code across all 15 event types, boolean-as-integer trap, `amount = 0` and `-1`, `received_at < ts`, extra unknown fields accepted, non-object JSON (`[]`, `"str"`).

---

## Phase 04 — Keyword Table Registry & Deterministic Rule Evaluator

- **Objective:** Implement the canonical Keyword Table registry and the strict AST Rule Evaluator (without English compilation yet).
- **Files to Create:**
  - `app/engine/keyword_table.py` (all 12 event types, 36 event fields, 8 built-in facts, 49 concrete `f.*` features with metadata)
  - `app/engine/rule_evaluator.py` (strict operators, `all`/`any`/`not`, priority + code-point `id` ordering, `stop`, `default`)
  - `tests/test_rule_evaluator.py`
- **Dependencies:** Phase 02.
- **Expected Behavior:** Given compiled rule ASTs and a fact map, produces exact `decision`, `reason_codes`, `matched_rules`, and `freeze` flag.
- **Acceptance Criteria:**
  - Strict JSON typing (`counterparty.is_new eq 1` → `False`).
  - Missing/null fact returns `False` for all operators except `is_missing` (including `neq` and `not_in`); `not` negates `False` → `True`.
  - Empty `all` → `True`; empty `any` → `False`; empty `in` → `False`; empty `not_in` → `True`.
  - Unicode NFC + lowercase substring matching for `contains_any` (including Bangla text and `""`).
- **Test Cases:** All 9 operators, type mismatches, missing facts, nested 5-level ASTs, priority ties broken by code-point `id`, disabled rules skipped, `stop: true` vs `stop: false`, default fallback.

---

## Phase 05 — Deterministic Natural-Language Rule Compiler

- **Objective:** Build the 4-stage deterministic English → AST compiler adhering strictly to `Rule Language §1.7` and `§2`.
- **Files to Create:**
  - `app/engine/rule_compiler.py` (quoted literal protection, outcome/stop extractor, recursive boolean group parser, atomic clause semantic linker)
  - `tests/test_rule_compiler.py`
- **Dependencies:** Phase 04 (`keyword_table.py`).
- **Expected Behavior:** Compiles natural English rule `text` into exact IR AST + `referenced_facts` in < 5 ms; raises `CompilationError` (`422`) on unparseable text; links unknown/undefined concepts to sentinel missing fact keywords.
- **Acceptance Criteria:**
  - Compiles all Night 0 rules (`R-1` and `R-2`, condition-first and outcome-first) to the exact ASTs shown in `Rule Language §1.7` (p. 8).
  - Handles all 49 `f.*` features, 8 built-in facts, 36 `event.*` fields, all operators, explicit type overrides (`"the number 1"`, `"the string \"7000\""`), empty lists/groups, `not`, nested `all`/`any`, Bangla quoted strings.
- **Test Cases:** Night 0 `R-1` & `R-2`, synthetic paraphrased rules covering every feature & operator, unknown feature (e.g., `"risk score"` or undefined window `40m`) mapped to missing sentinel, malformed rule triggering `422`.

---

## Phase 06 — Feature Engine (8 Built-in Facts + 49 Historical Features)

- **Objective:** Implement exact computation of all 8 built-in facts and all 49 `f.*` historical features over PostgreSQL event history.
- **Files to Create:**
  - `app/engine/features.py`
  - `tests/test_features.py`
- **Dependencies:** Phase 02, Phase 04.
- **Expected Behavior:** Computes only the facts referenced by enabled rules in the live ruleset; respects inclusive `[t - W, t]` windows, current-event inclusion rules, key matching, missing keys, and all-decision history visibility (including pre-`RULES_UPDATE` events and previously declined events).
- **Acceptance Criteria:**
  - 100% unit-test coverage across all 8 built-in facts and all 49 `f.*` features.
  - Exact boundary checks (`ts == t - W` included, `ts == t - W - 1s` excluded).
  - All 6 inclusive features (`f.agents_90m`, `f.card_max_120m`, `f.cp_senders_30m`, `f.out_sum_30m_inc`, `f.senders_15m`, `f.senders_to_cp_60m`) verified.
- **Test Cases:** Boundary window tests, `avg_monthly_out == 0` division guard, Dhaka calendar day rollover for `counterparty.first_seen_days`, `mins_since_*` flooring (59s = 0m, 60s = 1m), declined events still counted in `f.out_count_*`, missing grouping key returns `null`.

---

## Phase 07 — Banking Ledger & Decision Pipeline (Steps 1–7)

- **Objective:** Implement account balances, holds, freezes, `INTERNAL` transfers, `ANALYST_VERDICT`, `confirmed_fraud`, hourly hold capacity, and the 7-step decision pipeline.
- **Files to Create:**
  - `app/engine/ledger.py`
  - `app/engine/pipeline.py`
  - `tests/test_ledger_and_pipeline.py`
- **Dependencies:** Phase 02, Phase 04, Phase 05, Phase 06.
- **Expected Behavior:** Exact execution of Steps 1–7 inside one DB transaction per event; proper `balance_after`, `actions`, `facts`, and `explanation` generation.
- **Acceptance Criteria:**
  - Money-in credits frozen accounts and skips rules.
  - Frozen check (Step 2) precedes insufficient funds (Step 3), which precedes rules (Step 4).
  - Hold capacity (Step 5) downgrades `HOLD` → `APPROVE` with `["HOLD_CAPACITY_EXCEEDED"]`, preserves `matched_rules`, never replenishes on verdict.
  - `ANALYST_VERDICT` `FRAUD` releases open hold & sets `confirmed_fraud` on any `TRANSFER`; `LEGIT` captures open hold & credits `INTERNAL` receiver.
  - `FREEZE` triggers only on final `DECLINE` with a matched `freeze: true` `DECLINE` rule.
- **Test Cases:** Full pipeline matrix, `INTERNAL` transfer approve vs hold+legit vs hold+fraud, repeated/future/invalid `ANALYST_VERDICT`, hold capacity exhaustion across Dhaka hour boundaries, `422` on `SESSION_START` and `RULES_UPDATE`.

---

## Phase 08 — Sequence Manager, Out-of-Order Buffering & Idempotency

- **Objective:** Implement per-session `SessionSequencer` (OOO buffering + 1500 ms gap timer + `STALE_SEQ`), `IdempotencyManager` (`PAYLOAD_MISMATCH` + cached replay), and wire `POST /decide`.
- **Files to Create:**
  - `app/engine/idempotency.py`
  - `app/engine/sequencing.py`
  - Update `app/main.py` to wire full `POST /decide`
  - `tests/test_sequencing_and_idempotency.py`
- **Dependencies:** Phase 03, Phase 07.
- **Expected Behavior:** Out-of-order waves wait up to `1500 ms` and execute in `seq` order; dropped events time out once and later copies return `409 STALE_SEQ`; duplicates return exact original cached response even after `RULES_UPDATE`; mismatched payloads return `409 PAYLOAD_MISMATCH`; `400` errors never consume `seq`.
- **Acceptance Criteria:**
  - Out-of-order `[4, 3]` with 100 ms stagger resolves in < 200 ms.
  - Dropped `seq` resolves in ~1500 ms (well under 8 s timeout), and late copy at +4 s returns `409 STALE_SEQ`.
  - Rush-hour burst of 30 concurrent requests on the same account produces zero double-spends and 100% deterministic balances.
- **Test Cases:** OOO waves, dropped event + late `STALE_SEQ`, duplicate replay before & after `RULES_UPDATE`, `PAYLOAD_MISMATCH` (including type-only difference `1` vs `true`), `400` followed by valid event with same `seq`, 30-request rush hour, multi-session isolation.

---

## Phase 09 — Night 0 Regression Suite, Stress Testing & Deployment

- **Objective:** Replay `Night_Watch_Night_0.json` end-to-end (including `[4, 3]` OOO wave), run multi-night concurrency stress tests, and deploy to public HTTPS hosting.
- **Files to Create:**
  - `tests/fixtures/Night_Watch_Night_0.json`
  - `tests/test_night_0_e2e.py`
  - `tests/test_stress_concurrency.py`
- **Dependencies:** Phase 08.
- **Expected Behavior:** 100% exact field-by-field match on all 7 deliveries of `Night_Watch_Night_0.json`; zero errors under 10 simultaneous nights × 30-request bursts; deployed HTTPS service responds to `/health` and `/decide` well within timeout limits.
- **Acceptance Criteria:**
  - Full `pytest` suite green.
  - Live HTTPS deployment verified against `GET /health` and Night 0 replay script.
  - Uptime and single-worker configuration confirmed for the 48-hour evaluation window.
