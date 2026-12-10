# Night Watch — Edge Cases, Risks & Specification Ambiguities

---

## SPECIFICATION AMBIGUITIES

The following behaviors **cannot be established with 100% certainty** from `Night_Watch_Problem_Statement.pdf`, `Night_Watch_Rule_Language.pdf`, and `Night_Watch_Night_0.json` alone. Each item distinguishes **official requirements** from **engineering assumptions** and **questions to clarify with organizers (or via `Night Watch Participant Guidelines` if published)**.

### 1.1 Combining Multiple Matching Rules with Conflicting Decisions (`stop: false`)
- **Official Requirement:**
  - Enabled rules are evaluated in `(priority asc, id asc)` order.
  - A matching rule with `stop: false` allows later rules to be evaluated (`Rule Language §1.2`).
  - `matched_rules` contains all matched rule IDs in evaluation order (`Problem Statement §8.2`).
  - `reason_codes` comes from matched rules and *"Order matters"* (`Problem Statement §8.2`).
  - Step 6 states: *"The final decision is DECLINE and any matched DECLINE rule has `freeze: true`"* (`Problem Statement §10.2`), which confirms that multiple rules (including `DECLINE` and non-`DECLINE` rules) can match on the same event.
- **Ambiguity:** The documents do **not** explicitly state how the final `decision` is chosen when multiple matched rules have different decisions (e.g., Rule 1 = `HOLD`, Rule 2 = `APPROVE`; or Rule 1 = `DECLINE`, Rule 2 = `HOLD`).
- **Engineering Assumption (to verify):** Standard fraud-engine **severity precedence**: `DECLINE > HOLD > APPROVE` (most restrictive decision wins). Notice Step 6's phrasing (*"The final decision is DECLINE and any matched DECLINE rule has freeze: true"*) strongly aligns with `DECLINE` overriding `HOLD`/`APPROVE`.
- **Organizer Question:** When multiple rules match with `stop: false`, is the final decision determined by severity (`DECLINE > HOLD > APPROVE`), first-match, or last-match?

### 1.2 `reason_codes` Deduplication and `NONE` Handling on Multi-Match
- **Official Requirement:** `reason_codes` is an array *"From the matched rules, or one system code from the pipeline. Order matters. `["NONE"]` when there is nothing to report."* (`Problem Statement §8.2`).
- **Ambiguity:** If two matched rules both have `ACCOUNT_TAKEOVER`, should `reason_codes` be `["ACCOUNT_TAKEOVER"]` (deduplicated preserving first-seen order) or `["ACCOUNT_TAKEOVER", "ACCOUNT_TAKEOVER"]`? Similarly, if Rule 1 has `NONE` and Rule 2 has `MULE_ACTIVITY`, should `NONE` be omitted?
- **Engineering Assumption (to verify):** Deduplicate preserving evaluation order, and drop `NONE` whenever at least one non-`NONE` fraud family reason is present (returning `["NONE"]` only if all matched reasons are `NONE`).
- **Organizer Question:** Confirm deduplication and `NONE` filtering behavior for `reason_codes` when multiple rules match.

### 1.3 `facts` Output When an Earlier Rule Short-Circuits (`stop: true`)
- **Official Requirement:** *"Every response that reached the rule engine carries the value of every feature and every built-in fact that an enabled rule of the live ruleset reads, computed for this event, with `null` for a missing value."* (`Problem Statement §8.2`).
- **Ambiguity:** Does *"an enabled rule of the live ruleset"* mean **all** enabled rules in the live ruleset even if an earlier `stop: true` rule matched and prevented later rules from being evaluated?
- **Engineering Assumption:** Compute and emit facts for **all enabled rules in the live ruleset** (the literal wording of §8.2) rather than only evaluated rules.
- **Organizer Question:** Confirm whether facts read exclusively by enabled rules *after* a matching `stop: true` rule must still appear in `facts`.

### 1.4 Out-of-Order Chained Gaps & Gap Timer Semantics
- **Official Requirement:**
  - `gap_timeout_ms = 1500` ms in every night (`Problem Statement §6.2`).
  - Stagger inside an OOO wave is at most `100` ms; a late copy of a dropped event arrives at least `4` s after its slot was given up.
  - Per-request HTTP timeout is `8` s *"including events you hold back"* (`Problem Statement §12`).
- **Ambiguity:** If `seq 3` is dropped and both `seq 4` (at `t = 0 ms`) and `seq 5` (at `t = 50 ms`) arrive, how should the 1500 ms timer run? Also, what if `seq 3` and `seq 4` are *both* dropped and `seq 5` arrives — does `seq 5` wait 1500 ms once for the gap `[3, 4]`, or 1500 ms per missing `seq` (3000 ms)?
- **Engineering Assumption:** Use a **single per-gap timer** anchored to when the first event beyond `next_expected_seq` arrives. When 1500 ms elapses without `next_expected_seq` arriving, advance `next_expected_seq` directly to the lowest buffered `seq` (giving up all skipped `seq`s in that gap). This guarantees bounded latency well under 8 s.

### 1.5 `STALE_SEQ` vs. `400` Validation Order & Duplicate of a Given-Up Event
- **Official Requirement:**
  - `409 STALE_SEQ`: *"An event arrives after the night has already moved past its seq without it."*
  - *"Each invalid test event has exactly one problem."* (`Problem Statement §8.4`).
- **Ambiguity:** If a dropped `seq` arrives late (triggering `409 STALE_SEQ`), and is then sent a second time, it should still return `409 STALE_SEQ` (since `seq < next_expected_seq` and no cached response exists). Also, if an event arrives with `seq == 1` (`SESSION_START`) twice with the same payload, idempotency returns `200 ACK` (or `422` if it originally failed). What if a `SESSION_END` is processed and then another `seq > N` arrives?
- **Engineering Assumption:** `SESSION_END` does not lock out higher `seq` numbers unless specified; it simply records `ACK` and advances `next_expected_seq`.

### 1.6 `neq` Operator Type-Mismatch Behavior
- **Official Requirement:** `Rule Language §1.4` states: *"For every operator except `is_missing`, the leaf is `false` if the fact is missing, `null`, or of a type the operator or value does not accept. This includes `neq` and `not_in`."* And the `neq` row states: *"value: same JSON type as the fact"*.
- **Confirmation:** Therefore `{"fact": "counterparty.is_new", "op": "neq", "value": 1}` evaluates to **`false`** (not `true`) when `counterparty.is_new` is `true`, because `bool` ≠ `int` is a type mismatch. Our evaluator implements this strictly.

### 1.7 `counterparty.first_seen_days` When `first_seen` Is in the Future or Same Day
- **Official Requirement:** *"How many days ago, counted on a calendar in Dhaka, the customer first paid this payee. Missing if `first_seen` is `null`."* (`Rule Language §1.5`).
- **Engineering Assumption:** `(event_ts_dhaka.date() - date.fromisoformat(first_seen)).days`. Same day = `0`.

### 1.8 `f.out_count` / `f.out_sum` Inclusion of Declined / Held Events
- **Official Requirement:** `Rule Language §1.6 item 1` explicitly resolves this: *"History is every valid, non-duplicate event already processed in this night, in `seq` order, **whatever decision it got**."*
- **Important Implication:** Even a `DECLINE`d money-out event (including one declined at Step 2 `ACCOUNT_FROZEN` or Step 3 `INSUFFICIENT_FUNDS`) **is** in history and **does** count toward `f.out_count_*`, `f.out_sum_*`, `f.mins_since_out`, etc.!

---

## 2. High-Impact Edge Cases & Technical Risks

| # | Risk / Edge Case | Impact | Mitigation |
|---|---|---|---|
| 1 | **Pydantic type coercion** (`"100"` → `100`, `True` → `1`) | Fails `Validation` (7 marks) by accepting invalid types | Use strict JSON type checking (`not isinstance(v, bool)` for `int`, `StrictStr`, `StrictInt`, `StrictBool`) before domain logic |
| 2 | **Multi-worker Uvicorn breaks in-memory OOO waiters** | `seq 3` hits worker 2 while `seq 4` waits on worker 1 → false gap timeout & `STALE_SEQ` | Run single async worker (`uvicorn --workers 1`) so all coroutines share per-session `asyncio.Condition` |
| 3 | **Race condition on rush-hour bursts (~30 concurrent requests)** | Double-spend / wrong `balance_after` (12 Concurrency + 10 Ledger marks) | Strictly serialize per-session execution via Sequence Manager + `SELECT ... FOR UPDATE` in PostgreSQL |
| 4 | **`INTERNAL` transfer deadlocks or wrong receiver credit** | Wrong balance on receiver account | Lock both `A-` accounts in sorted `account_id` order; credit receiver immediately on `APPROVE`, only on `LEGIT` verdict if `HOLD` |
| 5 | **Using `received_at` instead of `ts`** | Wrong window calculations & OOO ordering | Never reference `received_at` anywhere except schema validation (`>= ts`) |
| 6 | **Missing `includes_current` distinction on 6 features** | Wrong `facts` & decisions (18 + 14 marks) | Explicitly test all 6 inclusive features: `f.agents_90m`, `f.card_max_120m`, `f.cp_senders_30m`, `f.out_sum_30m_inc`, `f.senders_15m`, `f.senders_to_cp_60m` |
| 7 | **32-bit integer overflow** | Crash on large Taka amounts or thresholds | Use PostgreSQL `BIGINT` (64-bit) / Python arbitrary-precision `int` |
| 8 | **Unicode NFC normalization in `contains_any`** | Fails Bangla/mixed memo matching | Apply `unicodedata.normalize("NFC", s).lower()` on both fact and every pattern |
| 9 | **Rule compiler failure (`422`) breaks session state** | Cascading failures across the night | Ensure `SESSION_START` `422` still creates session + accounts with `active_ruleset_id = NULL`, and `RULES_UPDATE` `422` preserves previous ruleset |
| 10 | **Free-tier hosting cold start or sleep during 48h window** | Server unreachable → zero marks on missed nights | Deploy on always-on hosting (or keep-alive ping); optimize startup time well under 90s |
