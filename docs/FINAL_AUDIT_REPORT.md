# Night Watch — Final Engineering Audit Report

**Audit Date:** 2026-12-10
**Scope:** Complete review of the Night Watch backend against `Night_Watch_Problem_Statement.pdf`, `Night_Watch_Rule_Language.pdf`, `Night_Watch_Night_0.json`, and `docs/REQUIREMENTS.md`.

---

## 1. Requirement-by-Requirement Audit

| Requirement Area | Implementation Files | Audit Status | Notes |
|---|---|---|---|
| **API Contract (`GET /health`, `POST /decide`)** | `app/api/routes/health.py`, `app/api/routes/decide.py`, `app/api/error_handlers.py` | **VERIFIED** | Exact `{"status":"ok"}` and `{"error":"<CODE>"}` responses; FastAPI default 422 & stack traces suppressed |
| **All 15 Official Event Types & Schema (§7)** | `app/schemas/events.py`, `app/services/event_validator.py` | **VERIFIED** | Strict Pydantic v2 (`strict=True`, `extra="ignore"`), BST `+06:00` whole-second timestamps, `received_at >= ts`, optional/nullable `memo`, required `counterparty.first_seen` key |
| **All 9 Official Error Codes (§8.4)** | `app/core/exceptions.py`, `app/services/event_validator.py`, `app/services/session_service.py`, `app/engine/sequencer.py` | **VERIFIED** | `400` (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`), `409` (`PAYLOAD_MISMATCH`, `STALE_SEQ`), `422` (`COMPILATION_FAILED`) |
| **Session Isolation & Persistence** | `app/models/entities.py`, `app/repositories/session_repository.py`, `app/services/session_service.py` | **VERIFIED** | All 8 tables partitioned by `session_id` with cascading FKs; verified with 5 simultaneous nights |
| **Idempotency & Canonical Payload Cache** | `app/core/canonical_json.py`, `app/services/session_service.py` | **VERIFIED** | Caches exact HTTP status (`200` and `422`) and JSON body; reordered keys match; differing payload returns `409 PAYLOAD_MISMATCH`; concurrent duplicates execute once |
| **Event Sequencing & Out-of-Order Handling** | `app/engine/sequencer.py` | **VERIFIED** | Strict `seq` order (never `received_at`); zero DB locks held during waits; `gap_timeout_ms` shared timer; late arrivals return `409 STALE_SEQ`; single-worker assumption explicitly documented |
| **Banking Ledger (§10.1–10.5)** | `app/services/ledger_service.py`, `app/repositories/ledger_repository.py` | **VERIFIED** | Whole-number `BIGINT` Taka (`available = posted - reserved`, zero floats); money-in credits frozen accounts; `HOLD`/`APPROVE`/`DECLINE`; `INTERNAL` transfer atomic debit/credit; `ANALYST_VERDICT` release/capture/`confirmed_fraud`; irreversible `FREEZE`; non-replenishing Dhaka-hour analyst capacity |
| **All 8 Built-in Facts & 49 Historical `f.*` Features** | `app/engine/keyword_table.py`, `app/engine/feature_engine.py`, `docs/FEATURE_CATALOG.md` | **VERIFIED** | 100% of official Keyword Table implemented with inclusive `[t - W, t]` windows, Dhaka timezone math, exact integer floor division, `includes_current` rules, and `None` on missing keys |
| **Deterministic Natural-Language Rule Compiler** | `app/engine/rule_compiler/*` | **VERIFIED** | Zero runtime LLM; 4-stage compiler handling Night 0 `R-1`/`R-2`, condition-first & outcome-first, 1- & 2-sentence rules, nested `all`/`any`/`not` (depth ≤ 5), Bangla/Unicode quotes, empty lists, explicit type overrides, `unknown.*` sentinels, and `422` on unsupported text |
| **Rule Evaluator & All 10 Operators** | `app/engine/rule_evaluator.py`, `app/engine/outcome_resolver.py` | **VERIFIED** | Strict `bool != int`, 64-bit whole numbers, Unicode NFC `contains_any`, missing/null/`not` semantics, priority + code-point `id` sorting, disabled rule skipping, `stop` short-circuiting, default fallback |
| **7-Step Decision Pipeline (§10.2)** | `app/services/decision_pipeline.py` | **VERIFIED** | Exact Steps 1–7 order; `matched_rules` preserved on `HOLD_CAPACITY_EXCEEDED`; `facts` contains only enabled rules' built-in facts & `f.*` features |
| **Night 0 Official Fixture (`docs/Night_Watch_Night_0.json`)** | `app/tests/test_campaign_properties_and_load.py`, `app/tests/test_decision_pipeline.py` | **VERIFIED** | 7 / 7 deliveries exact match including `[4, 3]` OOO wave and `seq 6` `HOLD` by `R-ATO-03` with `balance_after = 65000` |

---

## 2. Code Hygiene & Security Audit

- **No Placeholders or Mocks in Production Code:** Audited all files under `app/` (excluding `app/tests/`). Zero `TODO`/`FIXME`, zero mock business logic, zero hardcoded Night 0 IDs, rules, or balances.
- **No Secrets Committed:** `.env` is listed in `.gitignore`; `.env.example` contains only placeholder values; no credentials are hardcoded in Python, `Dockerfile`, or `docker-compose.yml`.
- **Container Hardening:** `Dockerfile` runs as non-root `appuser`, executes `alembic upgrade head` on startup, runs single-worker Uvicorn (`--workers 1 --proxy-headers`), and defines an HTTP `HEALTHCHECK`.
- **Error & Stack Trace Protection:** Global `Exception` handler logs full tracebacks internally via structured JSON logging while returning only `{"error":"INTERNAL_SERVER_ERROR"}` to clients; Swagger/ReDoc disabled when `APP_ENV=production`.
- **PaaS PostgreSQL Compatibility:** `Settings.async_database_url` automatically normalizes `postgres://` / `postgresql://` and `sslmode=require` for `asyncpg`.

---

## 3. Honest Limitations & Unverified Items

1. **Hidden Tests Not Accessed:** We have **no access to hidden evaluation nights**. Passing Night 0 and 96 automated tests validates specification compliance, not hidden-test phrasing edge cases. Any novel English phrasing outside `phrase_mapper.py` / `parser.py` fails safely with `422 COMPILATION_FAILED` rather than silently mis-compiling.
2. **Specification Ambiguities:** Multi-match conflicting decision precedence (`DECLINE > HOLD > APPROVE`) and `reason_codes` deduplication are isolated in `app/engine/outcome_resolver.py` and documented honestly in `docs/SPECIFICATION_AMBIGUITIES.md`.
3. **Live PostgreSQL & Docker Execution on This Host:** Because neither Docker Desktop nor PostgreSQL is installed on this local Windows machine, the 3 live-PostgreSQL tests in `app/tests/test_health.py` and `docker compose up` were **not** executed here and must be verified on the target deployment host/platform before submission lock.
