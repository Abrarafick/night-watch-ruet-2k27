# Night Watch — Comprehensive Test & Coverage Report

**Executed:** 2026-12-10 (Python 3.14.6, pytest 8.4.2, pytest-asyncio 0.26.0, pytest-cov 7.1.0)
**Command:**
```bash
.venv\Scripts\pytest.exe -v --cov=app --cov-report=term-missing -k "not (test_database_connects_successfully or test_health_endpoint_returns_ok or test_alembic_migration_runs_head)"
```

---

## 1. Executive Summary

| Metric | Result |
|---|---|
| **Executed Tests** | **96 PASSED, 0 FAILED** (`7.66s`) |
| **Unexecuted (Blocked by Host Environment)** | **3** (`test_database_connects_successfully`, `test_health_endpoint_returns_ok`, `test_alembic_migration_runs_head` — require live PostgreSQL / Docker Desktop, neither of which is installed on this Windows host; **NOT marked passed**) |
| **Total Line Coverage** | **91%** (`3,772` statements, `340` missed) |
| **Official Night 0 Fixture (`docs/Night_Watch_Night_0.json`)** | **7 / 7 deliveries EXACT MATCH** (including `[4, 3]` OOO wave) |
| **30-Request Rush-Hour Burst** | **PASSED** (`0` double-spends, all requests `< 8.0s`) |

---

## 2. Official Night 0 Regression Results (`docs/Night_Watch_Night_0.json`)

Executed via `test_official_docs_night_0_wave_regression` and `test_night_0_full_end_to_end_replay_exact_match` without hardcoding any fixture outputs:

| Seq | Wave / Arrival | Event Type | HTTP Status | Decision | Matched Rules | Reason Codes | Actions | `balance_after` | `facts` | Result |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `seq` (1st) | `SESSION_START` (`R-1`) | `200` | `ACK` | `[]` | `["NONE"]` | `[]` | *(omitted)* | *(omitted)* | **PASS** |
| 2 | `seq` (2nd) | `LOGIN` (`success: false`) | `200` | `ACK` | `[]` | `["NONE"]` | `[]` | *(omitted)* | *(omitted)* | **PASS** |
| 4 | `ooo` (3rd, before 3) | `SIM_SWAP` | `200` | `ACK` | `[]` | `["NONE"]` | `[]` | *(omitted)* | *(omitted)* | **PASS** |
| 3 | `ooo` (4th, +50ms) | `LOGIN` (`success: false`) | `200` | `ACK` | `[]` | `["NONE"]` | `[]` | *(omitted)* | *(omitted)* | **PASS** |
| 5 | `seq` (5th) | `RULES_UPDATE` (`R-2`) | `200` | `ACK` | `[]` | `["NONE"]` | `[]` | *(omitted)* | *(omitted)* | **PASS** |
| **6** | `seq` (6th) | `TRANSFER` (`15000`, `NPSB`, new payee `X-771`) | `200` | **`HOLD`** | **`["R-ATO-03"]`** | **`["ACCOUNT_TAKEOVER"]`** | `[]` | **`65000`** | `f.mins_since_sim_swap=15`, `counterparty.is_new=true`, `f.out_count_10m=0`, `f.failed_logins_45m=2` | **PASS** |
| 7 | `seq` (7th) | `SESSION_END` | `200` | `ACK` | `[]` | `["NONE"]` | `[]` | *(omitted)* | *(omitted)* | **PASS** |

---

## 3. Full Requirement Coverage Matrix (A–W)

| Area | Verification Suite(s) | Status |
|---|---|---|
| **A. API validation** | `test_validation.py` (55 tests: all 15 types, envelope, enums, timestamps, `memo`, extra fields, all `400` codes) | **PASSED** |
| **B. Session initialization** | `test_session_idempotency.py::test_session_start_loads_accounts_ruleset_and_idempotency` | **PASSED** |
| **C. Session isolation** | `test_session_idempotency.py`, `test_sequencing.py`, `test_campaign_properties_and_load.py` | **PASSED** |
| **D. Sequence ordering** | `test_sequencing.py` (`3 before 2`, `4 before 3`, `SESSION_END before seq 2`, inverted `received_at`) | **PASSED** |
| **E. Gap timeout** | `test_sequencing.py::test_missing_event_never_arrives_and_late_copy_is_stale_seq` | **PASSED** |
| **F. Late delivery** | `test_sequencing.py` (`409 STALE_SEQ` after gap skip) | **PASSED** |
| **G. Duplicate handling** | `test_session_idempotency.py`, `test_sequencing.py`, `test_campaign_properties_and_load.py` | **PASSED** |
| **H. Payload mismatch** | `test_session_idempotency.py`, `test_sequencing.py` (`409 PAYLOAD_MISMATCH` cached & pending) | **PASSED** |
| **I. Banking balance correctness** | `test_ledger.py`, `test_campaign_properties_and_load.py` (`posted - reserved == available`) | **PASSED** |
| **J. Insufficient funds** | `test_ledger.py`, `test_decision_pipeline.py`, `test_campaign_properties_and_load.py` | **PASSED** |
| **K. Account freeze** | `test_ledger.py`, `test_decision_pipeline.py` (blocks money-out, allows money-in) | **PASSED** |
| **L. Internal transfer** | `test_ledger.py` (immediate credit on `APPROVE`, deferred credit on `HOLD` + `LEGIT`, no credit on `FRAUD`) | **PASSED** |
| **M. Analyst verdicts** | `test_ledger.py`, `test_decision_pipeline.py` (`FRAUD` release + `confirmed_fraud`, `LEGIT` capture, repeated no-op) | **PASSED** |
| **N. Hold capacity** | `test_ledger.py`, `test_decision_pipeline.py` (Dhaka hour bucket, `HOLD_CAPACITY_EXCEEDED`, `matched_rules` preserved, no replenish) | **PASSED** |
| **O. Every historical feature** | `test_features.py` (all 8 built-in facts + all 49 `f.*` features, exact window boundaries, missing keys) | **PASSED** |
| **P. Every rule operator** | `test_rule_evaluator.py` (all 10 operators, strict `bool != int`, 64-bit ints, Unicode NFC, missing/`not`) | **PASSED** |
| **Q. Natural-language rule compilation** | `test_rule_compiler.py` (Night 0 `R-1` & `R-2`, outcome-first/condition-first, Bangla, empty lists, `422`) | **PASSED** |
| **R. Priority ordering** | `test_rule_compiler.py`, `test_rule_evaluator.py` (`priority ASC`, code-point `id ASC`) | **PASSED** |
| **S. Stop behavior** | `test_rule_evaluator.py` (`stop=true` halts evaluation; `stop=false` continues) | **PASSED** |
| **T. Rule updates** | `test_session_idempotency.py`, `test_decision_pipeline.py`, `test_campaign_properties_and_load.py` | **PASSED** |
| **U. Facts response** | `test_features.py`, `test_rule_evaluator.py`, `test_decision_pipeline.py` (enabled only, `null` preserved, no `event.*`) | **PASSED** |
| **V. Concurrency** | `test_session_idempotency.py`, `test_sequencing.py`, `test_campaign_properties_and_load.py` (30-burst + 5x10 multi-session) | **PASSED** |
| **W. Error handling** | `test_validation.py`, `test_session_idempotency.py`, `test_sequencing.py` (all `400`, `409`, `422` codes) | **PASSED** |

---

## 4. Property & Load Test Results

- **Accounting Invariant (`available == posted - sum(OPEN holds)`):** Verified after every single event across `HOLD`, `APPROVE`, `FRAUD` release, and `LEGIT` capture.
- **Duplicate Zero-Double-Effect:** Replaying every event 3x with reformatted JSON returned identical responses with zero balance or capacity drift.
- **Invalid Zero-Ledger-Effect:** Interleaving `400` errors before every valid event produced zero state mutation and did not consume `seq`.
- **Deterministic Compilation:** 20 consecutive compilations of Night 0 `R-2` produced identical ASTs.
- **30-Request Rush-Hour Burst:** 30 simultaneous shuffled 5,000-Taka transfers on a 100,000-Taka account produced exact sequential balances (`seq 2..21` `APPROVE` draining `100000 → 0`; `seq 22..31` `INSUFFICIENT_FUNDS`), zero double-spends, all requests well under `8.0s`.
- **5 Simultaneous Nights (50 Concurrent Shuffled Requests):** Completed well under `8.0s` with zero cross-session state leakage.

---

## 5. Line Coverage Report (Core Production Modules)

| Module | Statements | Missed | Coverage |
|---|---:|---:|---:|
| `app/api/routes/decide.py` | 10 | 0 | **100%** |
| `app/core/canonical_json.py` | 7 | 0 | **100%** |
| `app/core/exceptions.py` | 44 | 0 | **100%** |
| `app/engine/outcome_resolver.py` | 21 | 0 | **100%** |
| `app/engine/rule_compiler/ast_models.py` | 36 | 0 | **100%** |
| `app/engine/rule_compiler/compiler.py` | 23 | 0 | **100%** |
| `app/models/entities.py` | 110 | 0 | **100%** |
| `app/services/decision_pipeline.py` | 70 | 1 | **99%** |
| `app/engine/keyword_table.py` | 51 | 1 | **98%** |
| `app/schemas/events.py` | 131 | 2 | **98%** |
| `app/core/time_utils.py` | 24 | 1 | **96%** |
| `app/services/event_validator.py` | 57 | 2 | **96%** |
| `app/repositories/session_repository.py` | 66 | 3 | **95%** |
| `app/services/ledger_service.py` | 92 | 5 | **95%** |
| `app/engine/feature_engine.py` | 185 | 11 | **94%** |
| `app/engine/sequencer.py` | 181 | 11 | **94%** |
| `app/engine/rule_compiler/parser.py` | 215 | 17 | **92%** |
| `app/services/session_service.py` | 138 | 13 | **91%** |
| `app/repositories/ledger_repository.py` | 58 | 6 | **90%** |
| `app/engine/rule_evaluator.py` | 112 | 12 | **89%** |
| `app/engine/rule_compiler/outcome_extractor.py` | 72 | 9 | **88%** |
| `app/engine/rule_compiler/tokenizer.py` | 73 | 13 | **82%** |
| `app/engine/rule_compiler/phrase_mapper.py` | 363 | 146 | **60%** *(branches for all 49 feature & 36 event-field English phrasing variants)* |
| **TOTAL (all `app/` incl. tests)** | **3,772** | **340** | **91%** |

---

## 6. Pending Host-Environment Checks

Before final hackathon deployment, execute these 3 PostgreSQL-dependent checks against a live PostgreSQL instance (or via `docker compose up --build`):
1. `alembic upgrade head` (revisions `0001_initial_baseline` → `0002_core_night_watch_tables` → `0003_ledger_posted_reserved`).
2. `pytest -v app/tests/test_health.py` (`test_database_connects_successfully`, `test_health_endpoint_returns_ok`, `test_alembic_migration_runs_head`).
3. Live HTTPS smoke test (`GET /health` → `200 {"status":"ok"}` and `POST /decide` Night 0 replay against the deployed URL).
