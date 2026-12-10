# Night Watch — Event Processing Flow & Night 0 Analysis

## 1. End-to-End Event Lifecycle (`POST /decide`)

Every incoming HTTP request to `POST /decide` follows these deterministic stages:

### Stage 1: Raw Parsing & Stateless Validation (`400`)
1. Parse HTTP body as UTF-8 JSON. If invalid JSON or root is not a JSON `dict` → `400 {"error":"MALFORMED_JSON"}`.
2. Validate envelope: `session_id` (non-empty `str`), `seq` (`int`, not `bool`, `>= 1`), `type` (`str`), `ts` (strict `YYYY-MM-DDTHH:MM:SS+06:00`), `received_at` (strict `YYYY-MM-DDTHH:MM:SS+06:00`, `>= ts`).
3. Validate `type` is one of the 15 official event types → else `400 {"error":"UNKNOWN_TYPE"}`.
4. Validate type-specific required fields (missing or `null` → `400 {"error":"MISSING_FIELD"}`; except `memo` which may be absent/`null`, and `counterparty.first_seen` whose key is required while value may be `null`).
5. Validate strict types, enums, and value bounds (`amount > 0` integer, valid `rail`/`entry_mode`/`verdict`/`segment`/`age_band`, valid `YYYY-MM-DD` for `first_seen`) → else `400 {"error":"INVALID_FIELD"}`.
6. Ignore any extra unlisted fields.

### Stage 2: Idempotency Check (`200` / `422` / `409 PAYLOAD_MISMATCH`)
1. Query `events` for `(session_id, seq)`.
2. If found:
   - Compare canonicalized request JSON (strict JSON type-preserving comparison, e.g., `1 != true`) against stored `raw_payload`.
   - If identical → immediately return stored `(response_status, response_body)`.
   - If different → immediately return `409 {"error":"PAYLOAD_MISMATCH"}`.

### Stage 3: Session Existence & Account Check (`400`)
1. If `type != "SESSION_START"`:
   - Verify `session_id` exists in `sessions` → else `400 {"error":"UNKNOWN_SESSION"}`.
   - If money event: verify `account_id` exists in `accounts` for this session (and if `TRANSFER` with `rail == "INTERNAL"`, verify `counterparty.account_id` exists in `accounts`) → else `400 {"error":"UNKNOWN_ACCOUNT"}`.
   - *(All `400` errors exit here without consuming `seq` or altering state.)*

### Stage 4: Sequence Ordering & Out-of-Order Coordination (`409 STALE_SEQ`)
Implemented in `app/engine/sequencer.py` (`SequenceCoordinator`):
1. **Zero DB Locks Held While Waiting:** Before entering the in-memory coordinator, a short-lived read-only DB session checks `cached_responses`, `sessions` (`UNKNOWN_SESSION`), and `accounts` (`UNKNOWN_ACCOUNT`), then immediately closes. No database connection, transaction, or row lock is ever held while waiting for a missing `seq`.
2. **Per-Session `_SessionQueue` & Single-Leader Drain:**
   - Each `session_id` has an isolated `_SessionQueue` guarded by an `asyncio.Condition` (acquired only for in-memory transitions, never across DB I/O).
   - **Pending / In-Flight Duplicate Coalescing:** If a second request arrives for a `seq` that is currently buffered or executing:
     - Identical canonical payload → attaches an `asyncio.Future` to the same `_PendingEntry.waiters` list and returns the exact same `ProcessResult` once the single leader finishes.
     - Different canonical payload → immediately raises `409 PAYLOAD_MISMATCH`.
   - **Stale Check:** If `seq < next_expected_seq` and not found in `cached_responses` → raises `409 STALE_SEQ`.
   - **In-Order & Contiguous Drain:** When `seq == next_expected_seq`, any active gap timer is cancelled and a single drain coroutine processes all contiguous ready `seq`s (`next_expected_seq, next_expected_seq + 1, ...`) in strict ascending `seq` order (never `received_at` order), opening one fresh short-lived `AsyncSession` per event.
   - **Shared Gap Timer:** When `seq > next_expected_seq` and no drain is running, a single shared timer runs for `config.gap_timeout_ms` (`1500 ms`). If `next_expected_seq` does not arrive before timeout, the missing slot(s) are permanently skipped by advancing `next_expected_seq = min(pending.keys())` and draining immediately.
3. **Single-Worker Deployment Assumption:**
   - Because `_SessionQueue` and gap timers live in process memory, initial deployment **must run a single async Uvicorn worker (`--workers 1`)**. Multi-replica horizontal scaling is intentionally not claimed without adding distributed coordination (e.g., PostgreSQL advisory locks + `LISTEN/NOTIFY` or Redis streams).

### Stage 5: Transactional Execution (By Event Category)
Inside one PostgreSQL transaction (holding per-session lock):

- **`SESSION_START`:**
  - Compile `config.rules`.
  - If compilation succeeds: insert `sessions`, `accounts`, `rulesets`, `compiled_rules`, `events` (`200 ACK`), set `next_expected_seq = 2`.
  - If compilation fails: insert `sessions` (`active_ruleset_id = NULL`, storing `default_decision`/`default_reason`), `accounts`, `events` (`422 COMPILATION_FAILED`), set `next_expected_seq = 2`.
- **`RULES_UPDATE`:**
  - Compile `rules`.
  - If compilation succeeds: insert `rulesets`, `compiled_rules`, update `sessions.active_ruleset_id`, insert `events` (`200 ACK`).
  - If compilation fails: keep previous `active_ruleset_id`, insert `events` (`422 COMPILATION_FAILED`).
- **`ANALYST_VERDICT`:**
  - Record in `analyst_verdicts`.
  - Look up `ref_seq` in `events` and `holds`:
    - If `ref_seq` has an `OPEN` hold:
      - `FRAUD`: mark hold `RELEASED`, credit `amount` back to sender's `available_balance`.
      - `LEGIT`: mark hold `CAPTURED`; if `rail == "INTERNAL"`, credit `amount` to `counterparty_account_id`'s `available_balance`.
    - If `verdict == "FRAUD"` and `ref_seq` is a processed `TRANSFER` (regardless of its original decision): insert `(session_id, counterparty_account_id)` into `confirmed_fraud_payees` (`ON CONFLICT DO NOTHING`).
  - Store `events` (`200 ACK`).
- **Other Non-Money Events (`LOGIN`, `SIM_SWAP`, `DEVICE_CHANGE`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `SESSION_END`):**
  - Store event fields in `events` (`200 ACK`).
- **Money-In Events (`SALARY_CREDIT`, `REMITTANCE_IN`):**
  - Step 1: Credit `amount` to `account_id` (even if frozen).
  - Set `balance_after`, build `explanation`, store `events` (`200 APPROVE ["NONE"]`).
- **Money-Out Events (`TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`):**
  - Step 2: If `account.is_frozen` → `DECLINE ["ACCOUNT_FROZEN"]`, skip rules, set `balance_after`, store.
  - Step 3: If `account.available_balance < amount` → `DECLINE ["INSUFFICIENT_FUNDS"]`, skip rules, set `balance_after`, store.
  - Step 4: Compute all built-in facts and `f.*` features referenced by **enabled** rules in the active ruleset. Evaluate enabled rules in `(priority asc, id asc)` order.
  - Step 5: If decision is `HOLD`, check `hourly_hold_capacity` for Dhaka hour of `ts`. If `used_holds >= hold_capacity_per_hour`, change decision to `APPROVE` and `reason_codes` to `["HOLD_CAPACITY_EXCEEDED"]` (keep `matched_rules`). Otherwise increment `used_holds`.
  - Step 6: If final decision is `DECLINE` and any matched `DECLINE` rule has `freeze == True`: set `account.is_frozen = True`, `actions = [{"type":"FREEZE","account_id":account_id}]`. Else `actions = []`.
  - Step 7: Apply balance effects:
    - `APPROVE`: debit `account_id`; if `TRANSFER` & `rail == "INTERNAL"`, credit `counterparty.account_id`.
    - `HOLD`: subtract `amount` from `account_id.available_balance`; insert `OPEN` row in `holds`.
    - `DECLINE`: no balance change.
    - Set `balance_after`, build `explanation`, store `events` (`200`).

### Stage 6: Watermark Advance & Waiter Notification
1. Commit PostgreSQL transaction.
2. Increment `next_expected_seq` to `seq + 1`, cancel any obsolete gap timer, and `notify_all()` on the session's `asyncio.Condition`.
3. Return HTTP response to client.

---

## 2. Night 0 (`Night_Watch_Night_0.json`) — Event-by-Event Analysis

**Metadata:** `night: "P-03"`, `session_id: "S-014"`, `waves: [{"kind": "ooo", "order": [4, 3]}]`, `hold_capacity_per_hour: 5`, `gap_timeout_ms: 1500`.

| Seq | Event Type | `ts` (BST) | `received_at` (BST) | Arrival Order | Processing Order | Active Ruleset | Relevant Historical Facts | Expected Decision | Expected `balance_after` | State Changes |
|---|---|---|---|---|---|---|---|---|---|---|
| **1** | `SESSION_START` | 22:30:00 | 22:30:00 | 1st (`seq` wave) | 1st | `R-1` (`R-ATO-02`) | *(N/A)* | `ACK` (`["NONE"]`) | *(omitted)* | Create session `S-014`, account `A-113` (`balance=80000`, `C-113`), compile `R-1` |
| **2** | `LOGIN` (`success: false`) | 22:40:00 | 22:40:02 | 2nd (`seq` wave) | 2nd | `R-1` | *(N/A)* | `ACK` (`["NONE"]`) | *(omitted)* | Record failed login #1 for `C-113` at 22:40:00 |
| **4** | `SIM_SWAP` | 23:05:00 | 23:05:04 | **3rd** (`ooo` wave) | **4th** | `R-1` | *(held back until seq 3 completes)* | `ACK` (`["NONE"]`) | *(omitted)* | Record `SIM_SWAP` for `C-113` at 23:05:00 |
| **3** | `LOGIN` (`success: false`) | 23:03:00 | 23:06:10 | **4th** (`ooo` wave) | **3rd** | `R-1` | *(wakes seq 4 upon completion)* | `ACK` (`["NONE"]`) | *(omitted)* | Record failed login #2 for `C-113` at 23:03:00 |
| **5** | `RULES_UPDATE` | 23:10:00 | 23:10:00 | 5th (`seq` wave) | 5th | `R-2` (`R-ATO-02`, `R-ATO-03`) | *(N/A)* | `ACK` (`["NONE"]`) | *(omitted)* | Replace ruleset with `R-2` (reworded `R-ATO-02` + new `R-ATO-03`); history preserved |
| **6** | `TRANSFER` (`15000`, `NPSB`, new payee `X-771`) | 23:20:00 | 23:20:03 | 6th (`seq` wave) | 6th | `R-2` | `f.mins_since_sim_swap=15`, `counterparty.is_new=true`, `f.out_count_10m=0`, `f.failed_logins_45m=2` | `HOLD` (`["ACCOUNT_TAKEOVER"]`, matched `["R-ATO-03"]`) | `65000` | Reserve `15000` in `holds` (`OPEN`), `A-113.available_balance = 65000`, `hourly_hold_capacity[2026-12-10T23] = 1` |
| **7** | `SESSION_END` | 23:30:00 | 23:30:00 | 7th (`seq` wave) | 7th | `R-2` | *(N/A)* | `ACK` (`["NONE"]`) | *(omitted)* | Record `SESSION_END` |

---

## 3. Edge Cases Illustrated by Night 0

1. **Out-of-Order Arrival (`seq 4` before `seq 3`):**
   - `seq 4` (`ts=23:05:00`, `received_at=23:05:04`) arrives before `seq 3` (`ts=23:03:00`, `received_at=23:06:10`).
   - Notice `received_at` of `seq 3` is *later* than `seq 4`, proving `received_at` must never be used for ordering or time windows.
   - `seq 4` must wait for `seq 3` so history is committed in `seq` order `3 → 4`.
2. **Retroactive Feature Visibility After `RULES_UPDATE`:**
   - `R-ATO-03` is introduced at `seq 5` (`RULES_UPDATE`) and reads `f.failed_logins_45m`, which no rule in `R-1` ever read.
   - At `seq 6` (`ts=23:20:00`), window `[22:35:00, 23:20:00]` must count **both** failed logins from `seq 2` (`22:40:00`) and `seq 3` (`23:03:00`) that occurred *before* `RULES_UPDATE` → `f.failed_logins_45m = 2`.
3. **Rule Rewording Across Updates:**
   - `R-ATO-02` in `R-1` is worded condition-first (`"If the customer's SIM was swapped... then decline..."`), while in `R-2` it is worded outcome-first (`"Decline it as an account takeover and freeze the account when three things come together: ..."`). Both compile to the exact same AST.
4. **All Enabled Rules' Facts Echoed in `facts`:**
   - At `seq 6`, `R-ATO-02` did **not** match, yet its built-in facts and features (`counterparty.is_new`, `f.out_count_10m`, `f.mins_since_sim_swap`) **are** included in `facts` alongside `R-ATO-03`'s `f.failed_logins_45m`.
   - `event.amount` (read by `R-ATO-02`) is **NOT** echoed in `facts` because `event.*` fields must never be echoed.
5. **Hold Reservation Reduces `balance_after`:**
   - Opening balance `80000` minus held transfer `15000` yields `balance_after: 65000`.
6. **Non-Money Event Canonical Response:**
   - `seq 1, 2, 3, 4, 5, 7` omit `balance_after`, `facts`, and `explanation`, returning only `decision`, `reason_codes`, `matched_rules`, `actions`.

> **Regression Testing Policy:** `Night_Watch_Night_0.json` will be stored under `tests/fixtures/` and executed as an automated end-to-end replay test (including simulating the `[4, 3]` OOO wave). No values or rule texts from Night 0 may ever be hardcoded into application logic.
