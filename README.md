# Night Watch — Real-Time Banking Fraud Rule Engine

**RUET CSE Fest 2K27 — BYTE CITY AI Hackathon (Mission 01: Online Preliminary)**

- **Live HTTPS Base URL:** https://night-watch-api-40ys.onrender.com
- **Health Endpoint:** https://night-watch-api-40ys.onrender.com/health (`HTTP 200 {"status":"ok"}`)
- **Repository:** https://github.com/Abrarafick/night-watch-ruet-2k27
- **Deployed Application Commit:** `0546923f54dcfc38e853d762bbd906b87583e1b0`

Night Watch is a deterministic, stateful, real-time banking fraud rule engine exposed over HTTP. It processes concurrent simulated banking nights (`session_id`), maintains whole-number Taka accounting (`posted_balance`, `reserved_balance`, holds, freezes, internal transfers, analyst verdicts, Dhaka-hour analyst capacity), compiles spoken-English fraud rules into typed ASTs on the fly without any runtime LLM, computes all 8 built-in facts and 49 historical `f.*` features, and handles out-of-order, duplicated, and dropped deliveries within the 8-second HTTP timeout.

---

## Architecture

Modular async monolith backed by PostgreSQL:

- **API Layer (`app/api/`):** `GET /health`, `POST /decide`, FastAPI DI, and global exception handlers ensuring exact `{"error":"<CODE>"}` responses (never leaking stack traces or FastAPI default `422` validation payloads).
- **Event Validator (`app/schemas/events.py`, `app/services/event_validator.py`):** Strict Pydantic v2 models for all 15 official event types, whole-second BST (`+06:00`) timestamps, strict JSON typing (`bool != int`), optional `memo`, and extra-field ignoring.
- **Sequencing Engine (`app/engine/sequencer.py`):** Per-session `SequenceCoordinator` with out-of-order buffering, single-leader contiguous drain, duplicate request coalescing, shared `gap_timeout_ms` (`1500 ms`) timer, and zero DB locks held during waits.
- **Deterministic Rule Compiler (`app/engine/rule_compiler/`):** 4-stage compiler (literal protection → outcome/stop extraction → recursive boolean AST parser → Keyword Table semantic linker) with zero runtime LLM dependency.
- **Feature Engine (`app/engine/keyword_table.py`, `app/engine/feature_engine.py`):** Exact computation of all 8 built-in facts and 49 `f.*` historical features over session-isolated, `seq`-ordered history.
- **Rule Evaluator & Outcome Resolver (`app/engine/rule_evaluator.py`, `app/engine/outcome_resolver.py`):** Strict JSON-typed evaluation of all 10 operators, Unicode NFC `contains_any`, priority + code-point `id` ordering, `stop` semantics, and isolated multi-match resolution.
- **Banking Ledger & 7-Step Pipeline (`app/services/ledger_service.py`, `app/services/decision_pipeline.py`, `app/services/session_service.py`):** ACID transactional accounting (`available = posted - reserved`), `INTERNAL` transfers, `ANALYST_VERDICT`, `FREEZE`, and Dhaka-hour analyst hold capacity.

> **Single-Worker Concurrency Assumption:** Because per-session out-of-order waiters and gap timers live in process memory, deploy with **one async Uvicorn worker (`--workers 1`)**. Multi-replica horizontal scaling is intentionally not enabled without distributed coordination.

Full design and audit documents live in [`docs/`](docs/):
- [`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md) · [`docs/SYSTEM_ARCHITECTURE.md`](docs/SYSTEM_ARCHITECTURE.md) · [`docs/DATABASE_DESIGN.md`](docs/DATABASE_DESIGN.md)
- [`docs/EVENT_PROCESSING_FLOW.md`](docs/EVENT_PROCESSING_FLOW.md) · [`docs/FEATURE_CATALOG.md`](docs/FEATURE_CATALOG.md)
- [`docs/RULE_ENGINE_DESIGN.md`](docs/RULE_ENGINE_DESIGN.md) · [`docs/RULE_COMPILER_IMPLEMENTATION.md`](docs/RULE_COMPILER_IMPLEMENTATION.md)
- [`docs/SPECIFICATION_AMBIGUITIES.md`](docs/SPECIFICATION_AMBIGUITIES.md) · [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md) · [`docs/FINAL_AUDIT_REPORT.md`](docs/FINAL_AUDIT_REPORT.md)

---

## Technology Stack

- **Python 3.13+**
- **FastAPI** + **Uvicorn** (`--workers 1`, async I/O)
- **Pydantic v2** + **pydantic-settings**
- **PostgreSQL 16** + **SQLAlchemy 2 (asyncio)** + **asyncpg**
- **Alembic** (async migrations)
- **Pytest** + **pytest-asyncio** + **HTTPX** + **pytest-cov**
- **Docker** & **Docker Compose**

---

## Installation

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install -e ".[dev]"
```

---

## Environment Configuration

Copy `.env.example` to `.env` (never commit `.env`):

```bash
cp .env.example .env
```

| Variable | Description | Default |
|---|---|---|
| `APP_ENV` | `development` or `production` (disables `/docs` in production) | `production` |
| `LOG_LEVEL` | Structured JSON log level (`INFO`, `WARNING`, `ERROR`) | `INFO` |
| `PORT` | HTTP listen port | `8000` |
| `DATABASE_URL` | Full PostgreSQL URL (overrides `POSTGRES_*`; auto-normalizes `postgres://` and `sslmode=require`) | *(optional)* |
| `POSTGRES_HOST` / `PORT` / `USER` / `PASSWORD` / `DB` | Individual PostgreSQL connection parameters | `localhost:5432` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | SQLAlchemy async pool sizing | `10` / `20` |

---

## Database Migrations

Migrations run automatically on Docker container startup (`alembic upgrade head`). To run manually:

```bash
alembic upgrade head
```

Revisions:
1. `0001_initial_baseline` — Alembic version tracking baseline.
2. `0002_core_night_watch_tables` — Creates `sessions`, `accounts`, `rulesets`, `events`, `cached_responses`, `holds`, `analyst_capacity`, `confirmed_fraud_payees`.
3. `0003_ledger_posted_reserved` — Splits `accounts` into `posted_balance` and `reserved_balance`.

---

## Local Execution

### With Docker Compose (Recommended)
```bash
docker compose up --build -d
curl http://localhost:8000/health
# {"status":"ok"}
```

### Without Docker (Local PostgreSQL)
```bash
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

---

## Testing

```bash
# Run full unit, integration, Night 0 regression, property, and 30-request load tests:
pytest -v

# With line coverage report:
pytest -v --cov=app --cov-report=term-missing
```

---

## API Contract

| Method | Path | Response |
|---|---|---|
| `GET` | `/health` | `200 {"status":"ok"}` (`503` if PostgreSQL unreachable) |
| `POST` | `/decide` | `200` decision JSON (`decision`, `reason_codes`, `matched_rules`, `actions`, plus `balance_after`, `facts`, `explanation` on money events) |

**Error Responses:**
- `400`: `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`
- `409`: `PAYLOAD_MISMATCH`, `STALE_SEQ`
- `422`: `COMPILATION_FAILED` (only on `SESSION_START` / `RULES_UPDATE`)

---

## Deployment Instructions (Public HTTPS · 48-Hour Evaluation)

1. **Choose an always-on HTTPS platform** (e.g., Railway, Render, Fly.io, or a VPS behind Caddy/Nginx TLS) — avoid free tiers that sleep or expiring tunnels during the 48-hour evaluation window.
2. **Provision PostgreSQL 16** (managed Postgres or persistent volume).
3. **Deploy using the repository `Dockerfile`:**
   - Set `APP_ENV=production`, `LOG_LEVEL=INFO`, and `DATABASE_URL` (the service automatically normalizes `postgres://` and `sslmode=require` for `asyncpg`).
   - Keep **1 container replica** and **1 Uvicorn worker (`--workers 1`)**.
   - Container startup automatically runs `alembic upgrade head` before starting Uvicorn on `$PORT`.
4. **Verify live deployment:**
   ```bash
   curl -i https://<your-public-domain>/health
   # HTTP/2 200  {"status":"ok"}
   ```
5. **Keep service running** continuously through the entire 48-hour evaluation window (no redeploys or commits after 10:00 PM lock).

---

## AI Models & Coding Assistants Used

- **Development Assistance:** Google Antigravity (Gemini) was used as an AI coding assistant during architecture design, implementation, testing, and code auditing.
- **Runtime Service:** **No AI/LLM APIs or models are used at runtime.** Both natural-language rule compilation (`app/engine/rule_compiler/`) and transaction decision evaluation (`app/engine/rule_evaluator.py`) are 100% deterministic Python.
