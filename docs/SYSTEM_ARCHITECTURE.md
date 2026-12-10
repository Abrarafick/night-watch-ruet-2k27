# Night Watch — System Architecture

## 1. Architectural Principles

1. **Deterministic & Synchronous:** Every `POST /decide` request produces a deterministic response synchronously within the 8-second HTTP budget.
2. **Modular Monolith:** Single FastAPI service + PostgreSQL database. No microservices, message brokers, or distributed coordinators needed; all concurrency, sequencing, and persistence are cleanly managed inside one process (with async workers/locks) backed by PostgreSQL ACID transactions.
3. **Strict Session Isolation:** Every session (`session_id`) has isolated in-memory sequencing primitives (condition variables/waiters) and isolated PostgreSQL rows partitioned by `session_id`.
4. **No Runtime LLM for Transaction Decisions:** Rule evaluation and feature computation are 100% deterministic Python. Rule compilation happens only on `SESSION_START` and `RULES_UPDATE` using a deterministic controlled-grammar compiler.

---

## 2. Technology Stack Assessment

| Component | Choice | Compatibility & Notes |
|---|---|---|
| Runtime | Python 3.13 | Fully compatible; native arbitrary-precision `int` handles >32-bit Taka values safely |
| Web Framework | FastAPI + Uvicorn | Async I/O allows holding OOO HTTP requests open without blocking other sessions or rush-hour requests |
| Validation | Pydantic v2 + custom strict validator | **Important:** Pydantic v2 by default coerces types (e.g., `"123"` → `123`, `True` → `1`). We MUST use `strict=True` / manual JSON-type checks so `INVALID_FIELD` catches type mismatches (`bool` as `int`, numeric strings, etc.) |
| Database | PostgreSQL (via SQLAlchemy 2.0 + `asyncpg` or `psycopg3`) | ACID transactions, `BIGINT`/`NUMERIC` for >32-bit integers, `JSONB` for raw payloads and compiled ASTs |
| Testing | Pytest + `pytest-asyncio` + `httpx.AsyncClient` | Supports concurrent rush-hour simulation, OOO timing tests, and Night 0 regression testing |
| Containerization | Docker + Docker Compose | Reproducible local dev and deployment |

> **Worker Process Note:** Because out-of-order sequencing holds HTTP requests in memory waiting for missing `seq` numbers (up to 1500 ms), **Uvicorn must run with a single async worker (`--workers 1`)** per container instance (or use PostgreSQL `LISTEN/NOTIFY` if scaled horizontally). For this hackathon's load (several concurrent nights, bursts of ~30 requests), a single async Uvicorn worker handles hundreds of concurrent coroutines effortlessly and avoids cross-process OOO coordination overhead.

---

## 3. Component Architecture

```mermaid
flowchart TD
    Client["Grader / HTTP Client"] --> API["API Layer (FastAPI)<br/>GET /health · POST /decide"]
    API --> Val["Event Validator<br/>(JSON, Schema, Types, Enums)"]
    Val -->|400 Error| API
    Val --> Idem["Idempotency Manager<br/>(Cached seq & Payload Hash)"]
    Idem -->|Duplicate Hit / 409 Mismatch| API
    Idem --> Seq["Sequence Manager<br/>(Per-Session OOO Buffer & Gap Timer)"]
    Seq -->|409 STALE_SEQ| API
    Seq --> Sess["Session Manager<br/>(Session Lock & Lifecycle)"]

    Sess -->|SESSION_START / RULES_UPDATE| Comp["Rule Compiler<br/>(English -> AST)"]
    Comp -->|422 COMPILATION_FAILED| Resp["Response Builder"]
    Sess -->|Money Event| Pipe["Decision Pipeline<br/>(Steps 1-7)"]
    Sess -->|ANALYST_VERDICT| Ledger["Banking Ledger<br/>(Balances, Holds, Freezes, Fraud Payees)"]
    Sess -->|Non-Money Event| Hist["Event History Manager"]

    Pipe --> Ledger
    Pipe --> Feat["Feature Engine<br/>(8 Built-in Facts + 49 Features)"]
    Feat --> Hist
    Pipe --> Eval["Rule Evaluator<br/>(AST Eval, Priority, Stop)"]
    Pipe --> Hist
    Pipe --> Resp

    Ledger --> DB[("PostgreSQL<br/>(SQLAlchemy)")]
    Hist --> DB
    Idem --> DB
    Sess --> DB
    Resp --> API
```

---

## 4. Component Responsibilities

| Component | Responsibility |
|---|---|
| **API Layer** | Exposes `GET /health` and `POST /decide`. Parses raw body bytes (detecting `MALFORMED_JSON`), invokes Validator, maps domain exceptions to exact HTTP status + `{"error": ...}` JSON. |
| **Event Validator** | Performs strict schema validation (required fields, non-null checks, strict JSON types, valid enums, ISO-8601 `+06:00` timestamps, positive `amount`, `seq >= 1`, `UNKNOWN_TYPE`). Never mutates state. |
| **Idempotency Manager** | Checks if `(session_id, seq)` already exists in DB. Compares canonical JSON payload against stored payload: exact match → returns cached `(status_code, response_body)`; mismatch → raises `409 PAYLOAD_MISMATCH`. |
| **Sequence Manager** | Maintains per-session `next_expected_seq` and an in-memory `asyncio.Condition` + gap timer (`config.gap_timeout_ms = 1500ms`). If `seq < next_expected_seq` (and not already stored), raises `409 STALE_SEQ`. If `seq > next_expected_seq`, waits until earlier `seq`s complete or the gap timer expires and marks missing slots as given-up. |
| **Session Manager** | Coordinates session creation (`SESSION_START`), account registration, active ruleset pointer, and per-session serialization lock so only one `seq` mutates a session's state at a time. Verifies `UNKNOWN_SESSION` and `UNKNOWN_ACCOUNT`. |
| **Rule Compiler** | Deterministically compiles English rule `text` into typed AST (`when`, `then`, `stop`) using the Keyword Table and §1.7 conventions. Extracts referenced built-in facts and `f.*` features per rule. Raises `COMPILATION_FAILED` (`422`) on unparseable text. |
| **Event History Manager** | Persists every valid processed event (with normalized fields and `ts`) in `seq` order and provides indexed queries by `(session_id, key_type, key_value, ts_window)` for the Feature Engine. |
| **Feature Engine** | Computes the 8 built-in facts and 49 historical `f.*` features on demand for the exact set of facts referenced by enabled rules in the live ruleset. Handles inclusive `[t - W, t]` windows, current-event inclusion rules, Dhaka timezone calendar math, and missing keys. |
| **Rule Evaluator** | Sorts enabled compiled rules by `(priority asc, id asc)`, evaluates condition ASTs with strict typing and missing-value semantics, respects `stop: true`, collects `matched_rules`, `reason_codes`, `freeze` flag, and falls back to `ruleset.default` when nothing matches. |
| **Banking Ledger** | Manages account balances, available balance calculation, `HOLD` reservations, `INTERNAL` transfer credits, `ANALYST_VERDICT` release/capture, `confirmed_fraud` payees, account `FREEZE` flags, and Dhaka-hour `hold_capacity_per_hour` counters — all inside a single PostgreSQL transaction per event. |
| **Decision Pipeline** | Orchestrates Steps 1–7 for money events: Money-in → Frozen check → Funds check → Rule engine → Hold capacity → Freeze → Apply & Store. |
| **Response Builder** | Formats the final JSON response (`decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, `facts`, `explanation`) adhering strictly to the schema (omitting `event.*`, disabled rules' facts, and `balance_after` on non-money events). |

---

## 5. Request-Processing Sequence Diagram

```mermaid
sequenceDiagram
    participant G as Grader
    participant API as FastAPI /decide
    participant V as Validator
    participant I as Idempotency Mgr
    participant S as Sequence Mgr
    participant P as Pipeline / Ledger / Engine
    participant DB as PostgreSQL

    G->>API: POST /decide (event JSON)
    API->>V: Parse JSON & validate schema/types
    alt Invalid JSON or schema
        V-->>API: 400 (MALFORMED_JSON / MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE)
        API-->>G: 400 {"error":"..."}
    end

    API->>I: Check (session_id, seq) in DB
    alt Already processed
        I->>DB: Fetch cached response & payload
        alt Payload matches
            I-->>API: Cached (status, body)
            API-->>G: Exact original response
        else Payload differs
            I-->>API: 409 PAYLOAD_MISMATCH
            API-->>G: 409 {"error":"PAYLOAD_MISMATCH"}
        end
    end

    API->>S: Acquire turn for (session_id, seq)
    alt seq < next_expected_seq (given up)
        S-->>API: 409 STALE_SEQ
        API-->>G: 409 {"error":"STALE_SEQ"}
    else seq > next_expected_seq
        Note over S: Hold coroutine up to gap_timeout_ms (1500ms)<br/>waiting for earlier seq(s)
    end

    S->>P: Execute event in seq order (single DB transaction)
    P->>DB: Check session/accounts, read history & ledger
    alt UNKNOWN_SESSION / UNKNOWN_ACCOUNT
        P-->>API: 400 error (do NOT advance next_expected_seq)
        API-->>G: 400 {"error":"..."}
    end
    P->>P: Compute facts -> Evaluate rules -> Apply ledger/holds/freeze
    P->>DB: Commit state + event history + cached response
    P-->>S: Mark seq complete, advance next_expected_seq, notify waiters
    S-->>API: Final response (200 or 422)
    API-->>G: HTTP 200 JSON response
```

---

## 6. Proposed Directory Layout

```text
ruet/
├── docs/                          # Phase 01 blueprints & official specs
├── app/
│   ├── main.py                    # FastAPI app, /health, /decide
│   ├── config.py                  # Env settings (DATABASE_URL, etc.)
│   ├── db/
│   │   ├── session.py             # SQLAlchemy async engine & sessionmaker
│   │   └── models.py              # PostgreSQL ORM tables
│   ├── schemas/
│   │   ├── events.py              # Strict event validation
│   │   └── responses.py           # Response & error models
│   ├── engine/
│   │   ├── sequencing.py          # Per-session OOO buffer & gap timer
│   │   ├── idempotency.py         # Payload comparison & cache lookup
│   │   ├── pipeline.py            # Steps 1-7 orchestration
│   │   ├── ledger.py              # Balances, holds, freezes, verdicts, capacity
│   │   ├── features.py            # 8 built-in facts + 49 f.* features
│   │   ├── rule_compiler.py       # Deterministic English -> AST compiler
│   │   ├── keyword_table.py       # Canonical registry of all facts & features
│   │   └── rule_evaluator.py      # Strict AST evaluator
│   └── utils/
│       └── time_utils.py          # Dhaka (UTC+06:00) parsing & calendar math
├── tests/
│   ├── fixtures/                  # Night_Watch_Night_0.json
│   └── ...                        # Unit, concurrency, OOO, E2E test suites
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```
