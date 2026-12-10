# Night Watch — PostgreSQL Database Design

## 1. Design Principles

1. **Full Session Isolation:** Every table is scoped by `session_id` (foreign key to `sessions.session_id`), guaranteeing zero cross-night leakage.
2. **Large-Integer Safety:** Because `Rule Language §1.4` states that numeric values may exceed 32 bits, all monetary balances, amounts, and sequence numbers use PostgreSQL `BIGINT` (64-bit) — or `NUMERIC(38, 0)` where arbitrary precision is desired.
3. **Single-Transaction Atomicity:** Processing one event (`seq`) reads state, updates ledger/holds/freezes/capacity, appends event history, updates `next_expected_seq`, and stores the cached idempotent response in **one PostgreSQL ACID transaction**.
4. **No Redundant State:** Account `available_balance` is maintained atomically on `accounts` (updated on every debit, credit, hold reservation, and hold release), while `holds` tracks individual open/resolved holds for `ANALYST_VERDICT` processing.

---

## 2. Entity-Relationship Diagram

```mermaid
erDiagram
    SESSIONS ||--o{ ACCOUNTS : "has"
    SESSIONS ||--o{ RULESETS : "has"
    RULESETS ||--o{ COMPILED_RULES : "contains"
    SESSIONS ||--o{ EVENTS : "records"
    SESSIONS ||--o{ HOLDS : "tracks"
    SESSIONS ||--o{ ANALYST_VERDICTS : "receives"
    SESSIONS ||--o{ CONFIRMED_FRAUD_PAYEES : "marks"
    SESSIONS ||--o{ HOURLY_HOLD_CAPACITY : "counts"
    ACCOUNTS ||--o{ HOLDS : "reserves"

    SESSIONS {
        text session_id PK
        timestamptz night_start
        timestamptz night_end
        int hold_capacity_per_hour
        int gap_timeout_ms
        bigint next_expected_seq
        bigint active_ruleset_id FK
        timestamptz created_at
    }

    ACCOUNTS {
        text session_id PK
        text account_id PK
        text customer_id
        bigint opening_balance
        bigint available_balance
        boolean is_frozen
        bigint frozen_at_seq
    }

    RULESETS {
        bigserial id PK
        text session_id FK
        bigint activated_at_seq
        text version
        text default_decision
        text default_reason
    }

    COMPILED_RULES {
        bigserial id PK
        bigint ruleset_id FK
        text rule_id
        int priority
        boolean enabled
        text raw_text
        jsonb condition_ast
        text decision
        text reason
        boolean freeze
        boolean stop
        jsonb referenced_facts
    }

    EVENTS {
        text session_id PK
        bigint seq PK
        text event_type
        timestamptz ts
        text customer_id
        text account_id
        text card_id
        text device_id
        text counterparty_account_id
        text agent_id
        bigint amount
        boolean login_success
        text memo
        text reset_method
        text new_device_id
        boolean counterparty_is_new
        jsonb raw_payload
        text payload_hash
        int response_status
        jsonb response_body
        text decision
    }

    HOLDS {
        text session_id PK
        bigint seq PK
        text account_id
        text counterparty_account_id
        text rail
        bigint amount
        text status
        bigint resolved_by_seq
    }

    ANALYST_VERDICTS {
        text session_id PK
        bigint seq PK
        bigint ref_seq
        text verdict
    }

    CONFIRMED_FRAUD_PAYEES {
        text session_id PK
        text payee_account_id PK
        bigint confirmed_at_seq
    }

    HOURLY_HOLD_CAPACITY {
        text session_id PK
        text dhaka_hour_bucket PK
        int used_holds
    }
```

---

## 3. Table Definitions, Keys & Constraints

### 3.1 `sessions`
Stores per-night configuration, sequencing watermark, and active ruleset pointer.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `session_id` | `TEXT` | `PRIMARY KEY` | Unique night identifier |
| `night_start` | `TIMESTAMPTZ` | `NOT NULL` | From `config.night_start` |
| `night_end` | `TIMESTAMPTZ` | `NOT NULL` | From `config.night_end` |
| `hold_capacity_per_hour` | `INTEGER` | `NOT NULL` | From `config.hold_capacity_per_hour` |
| `gap_timeout_ms` | `INTEGER` | `NOT NULL` | `1500` |
| `next_expected_seq` | `BIGINT` | `NOT NULL DEFAULT 2` | Starts at `2` after `SESSION_START` (`seq = 1`) |
| `active_ruleset_id` | `BIGINT` | `NULLABLE REFERENCES rulesets(id)` | `NULL` if `SESSION_START` ruleset failed compilation (`422`) |
| `default_decision` | `TEXT` | `NOT NULL` | Fallback decision if `active_ruleset_id` is `NULL` |
| `default_reason` | `TEXT` | `NOT NULL` | Fallback reason if `active_ruleset_id` is `NULL` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Diagnostics |

### 3.2 `accounts`
Stores all `A-` accounts registered in `SESSION_START`, their real-time available balance, and freeze state.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `session_id` | `TEXT` | `PK, FK -> sessions(session_id) ON DELETE CASCADE` | |
| `account_id` | `TEXT` | `PK` | e.g., `A-113` |
| `customer_id` | `TEXT` | `NOT NULL` | 1-to-1 with `account_id` |
| `opening_balance` | `BIGINT` | `NOT NULL` | From `config.accounts` |
| `available_balance` | `BIGINT` | `NOT NULL` | Updated on debits, credits, holds, hold releases |
| `is_frozen` | `BOOLEAN` | `NOT NULL DEFAULT FALSE` | Irreversible once `TRUE` |
| `frozen_at_seq` | `BIGINT` | `NULLABLE` | Audit trail |

- **Unique Constraint:** `(session_id, customer_id)` (official spec: each customer owns exactly one account).

### 3.3 `rulesets` & `compiled_rules`
Stores compiled rulesets from `SESSION_START` and `RULES_UPDATE`.

**`rulesets`:**
- `id` (`BIGSERIAL PK`), `session_id` (`FK`), `activated_at_seq` (`BIGINT NOT NULL`), `version` (`TEXT NOT NULL`), `default_decision` (`TEXT NOT NULL`), `default_reason` (`TEXT NOT NULL`).
- **Unique:** `(session_id, activated_at_seq)`.

**`compiled_rules`:**
- `id` (`BIGSERIAL PK`), `ruleset_id` (`FK -> rulesets(id) ON DELETE CASCADE`), `rule_id` (`TEXT NOT NULL`), `priority` (`INTEGER NOT NULL`), `enabled` (`BOOLEAN NOT NULL`), `raw_text` (`TEXT NOT NULL`), `condition_ast` (`JSONB NOT NULL`), `decision` (`TEXT NOT NULL`), `reason` (`TEXT NOT NULL`), `freeze` (`BOOLEAN NOT NULL DEFAULT FALSE`), `stop` (`BOOLEAN NOT NULL`), `referenced_facts` (`JSONB NOT NULL` — array of built-in facts & `f.*` keywords referenced by this rule).
- **Unique:** `(ruleset_id, rule_id)`.
- **Index:** `(ruleset_id, enabled, priority, rule_id)` for exact evaluation ordering.

### 3.4 `events` (Event History + Idempotency Cache)
Unified table storing every processed (valid `200` or `422`) event, its extracted feature-indexing columns, canonical payload for idempotency checks, and exact cached HTTP response.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `session_id` | `TEXT` | `PK, FK -> sessions(session_id) ON DELETE CASCADE` | |
| `seq` | `BIGINT` | `PK` | Exact event sequence |
| `event_type` | `TEXT` | `NOT NULL` | One of 15 types |
| `ts` | `TIMESTAMPTZ` | `NOT NULL` | Event timestamp (used for all windows) |
| `customer_id` | `TEXT` | `NULLABLE` | Feature grouping key |
| `account_id` | `TEXT` | `NULLABLE` | Feature grouping key |
| `card_id` | `TEXT` | `NULLABLE` | Feature grouping key |
| `device_id` | `TEXT` | `NULLABLE` | Feature grouping key |
| `counterparty_account_id` | `TEXT` | `NULLABLE` | Feature grouping key (`TRANSFER` / `BENEFICIARY_ADD`) |
| `agent_id` | `TEXT` | `NULLABLE` | For `f.agents_90m` |
| `amount` | `BIGINT` | `NULLABLE` | For sum/max/filter features |
| `login_success` | `BOOLEAN` | `NULLABLE` | For `LOGIN` features |
| `memo` | `TEXT` | `NULLABLE` | For `f.last_memo`, `f.last_out_memo` |
| `reset_method` | `TEXT` | `NULLABLE` | For `f.last_reset_method` |
| `new_device_id` | `TEXT` | `NULLABLE` | For `f.new_device` |
| `counterparty_is_new` | `BOOLEAN` | `NULLABLE` | For `f.out_new_sum_90m` |
| `raw_payload` | `JSONB` | `NOT NULL` | Exact original request JSON for payload comparison |
| `payload_hash` | `TEXT` | `NOT NULL` | SHA-256 of canonicalized JSON for fast equality check |
| `response_status` | `INTEGER` | `NOT NULL` | `200` or `422` |
| `response_body` | `JSONB` | `NOT NULL` | Exact cached response returned on duplicate `seq` |
| `decision` | `TEXT` | `NULLABLE` | `APPROVE`, `HOLD`, `DECLINE`, `ACK`, or `NULL` on `422` |

**Composite Indexes for Fast Feature Queries:**
- `idx_events_acct_ts ON events (session_id, account_id, ts)`
- `idx_events_cust_ts ON events (session_id, customer_id, ts)`
- `idx_events_card_ts ON events (session_id, card_id, ts)`
- `idx_events_dev_ts ON events (session_id, device_id, ts)`
- `idx_events_cp_ts ON events (session_id, counterparty_account_id, ts)`

> **Note:** Combining event history and cached responses in `events` eliminates redundant storage and guarantees that an event is in history **if and only if** it was validly processed and stored (excluding `422` events from feature scans via `response_status = 200`).

### 3.5 `holds`
Tracks money-out events whose final decision was `HOLD`, enabling `ANALYST_VERDICT` resolution.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `session_id` | `TEXT` | `PK, FK -> sessions(session_id) ON DELETE CASCADE` | |
| `seq` | `BIGINT` | `PK` | The held event's `seq` |
| `account_id` | `TEXT` | `NOT NULL` | Sender account |
| `counterparty_account_id` | `TEXT` | `NULLABLE` | Receiver account (if `TRANSFER`) |
| `rail` | `TEXT` | `NULLABLE` | `INTERNAL` requires crediting receiver on `LEGIT` |
| `amount` | `BIGINT` | `NOT NULL` | Reserved amount |
| `status` | `TEXT` | `NOT NULL` | `OPEN`, `RELEASED` (`FRAUD`), or `CAPTURED` (`LEGIT`) |
| `resolved_by_seq` | `BIGINT` | `NULLABLE` | `ANALYST_VERDICT` seq that resolved it |

### 3.6 `analyst_verdicts`
Audit record of processed `ANALYST_VERDICT` events.

- `session_id` (`PK, FK`), `seq` (`PK`), `ref_seq` (`BIGINT NOT NULL`), `verdict` (`TEXT NOT NULL` — `FRAUD | LEGIT`).

### 3.7 `confirmed_fraud_payees`
Tracks payees confirmed as fraudsters via any `ANALYST_VERDICT` (`FRAUD`) targeting a `TRANSFER`.

- `session_id` (`PK, FK`), `payee_account_id` (`PK`), `confirmed_at_seq` (`BIGINT NOT NULL`).
- Supports `INSERT ... ON CONFLICT DO NOTHING` for idempotent repeated verdicts.

### 3.8 `hourly_hold_capacity`
Tracks consumed analyst hold slots per Dhaka clock hour per session.

- `session_id` (`PK, FK`), `dhaka_hour_bucket` (`TEXT PK`, format `YYYY-MM-DDTHH`, e.g., `2026-12-10T23`), `used_holds` (`INTEGER NOT NULL DEFAULT 0`).
- Only incremented when final decision is `HOLD`; **never decremented** on analyst verdict.

---

## 4. Transaction Boundaries & Concurrency Control

1. **Per-Session Serialization:** The Sequence Manager guarantees that within a given `session_id`, only **one** `seq` executes the pipeline at a time.
2. **Row-Level Safety (Defense in Depth):** Inside each event's database transaction:
   - Lock the `sessions` row (`SELECT ... FOR UPDATE`) at transaction start.
   - Lock involved `accounts` rows in deterministic `account_id` ascending order (prevents deadlocks on `INTERNAL` transfers touching two `A-` accounts).
3. **Invalid Events (`400`) & Conflicts (`409`):** Never open a write transaction; immediately rollback/return without touching `events` or `next_expected_seq`.
4. **Compilation Failure (`422`):** Still executes inside a transaction to record the `events` row (for duplicate caching and `seq` consumption) and advance `next_expected_seq`. On `SESSION_START` `422`, `sessions` and `accounts` are committed with `active_ruleset_id = NULL`.
