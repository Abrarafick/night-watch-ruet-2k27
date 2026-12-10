# Night Watch — Complete Requirements Specification

> **Source of Truth:**
> - `Night_Watch_Problem_Statement.pdf` (RUET CSE Fest 2K27 — BYTE CITY AI Hackathon, Mission 01: Online Preliminary)
> - `Night_Watch_Rule_Language.pdf`
> - `Night_Watch_Night_0.json`

This document consolidates every official requirement without inventing behavior or silently resolving specification ambiguities. All unresolved or underspecified items are isolated in `docs/EDGE_CASES_AND_RISKS.md` under **SPECIFICATION AMBIGUITIES**.

---

## A. API Contract & Response Schema

The service is a standalone HTTPS backend with **no frontend** and **no outbound callbacks or polling**. Every decision is returned synchronously in the HTTP response.

### Endpoints

| Method | Path | Purpose | Readiness / Timeout |
|---|---|---|---|
| `GET` | `/health` | Return `{"status":"ok"}` with HTTP `200` | Grader waits up to **90 seconds** before the first night (cold starts acceptable) |
| `POST` | `/decide` | Receive one JSON event and return one JSON response | **8-second** per-request HTTP timeout (including out-of-order hold-back time and rule compilation time) |

### HTTP Behaviour

| Response | Grader Treatment |
|---|---|
| `200` with valid JSON body | Graded field-by-field against expected response |
| `400` or `409` with `{"error":"<CODE>"}` | Correct only if expected response is that exact status and error code |
| `422` with `{"error":"COMPILATION_FAILED"}` | Allowed **only** on `SESSION_START` and `RULES_UPDATE`. Never the expected answer; takes its `seq` turn; night continues |
| Any other status or non-JSON body | Every check on that event fails |
| Timeout (> 8s) | Every check on that event fails; event has no effect on Taka score |
| Server down / unreachable | Every check until recovery fails; no reruns |

### Response Schema (`HTTP 200`)

```json
{
  "decision": "APPROVE" | "HOLD" | "DECLINE" | "ACK",
  "reason_codes": ["..."],
  "matched_rules": ["..."],
  "actions": [ { "type": "FREEZE", "account_id": "A-..." } ],
  "balance_after": 65000,
  "facts": { "fact_name": "value" },
  "explanation": "Human-readable explanation"
}
```

| Field | Type | Rules |
|---|---|---|
| `decision` | enum | `APPROVE`, `HOLD`, or `DECLINE` for money-out events; `APPROVE` for money-in events; `ACK` for all non-money events |
| `reason_codes` | `string[]` | From matched rules, or a single pipeline system code. **Order matters.** `["NONE"]` when nothing to report |
| `matched_rules` | `string[]` | Matched rule IDs in evaluation order. `[]` if no rule matched or rules were not evaluated |
| `actions` | `object[]` | `[]`, or a single `{"type":"FREEZE","account_id":"<account_id>"}` (Pipeline Step 6) |
| `balance_after` | `integer` (optional/null) | Available balance of `account_id` after this event. **Money events only**; omit or send `null` otherwise |
| `facts` | `object` (optional) | Required on events that reached the rule engine (Step 4). Must contain **every feature (`f.*`) and every built-in fact** read by any **enabled** rule in the live ruleset, with `null` for missing values. **Do NOT echo** `event.*` fields, disabled rules' facts, or unread features. Names not in the keyword table are not graded (echo as `null` or omit). Events that did not reach Step 4 may omit `facts` or send `{}` |
| `explanation` | `string` | Required on every money event. Human-readable, faithful to rules and facts. Not scored |

**Non-money event canonical response:**
```json
{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
```

Enum values must match exact uppercase with underscores. Extra unlisted fields in responses are ignored.

---

## B. Event Types & Request Schema

### Envelope (Required on Every Event)

| Field | Type | Meaning |
|---|---|---|
| `session_id` | `string` | Micro-night identifier; all state is strictly isolated per session |
| `seq` | `integer` | Sequence number `1..N`; event identity and logical order |
| `type` | `string` | One of the 15 official event types |
| `ts` | `timestamp` | Event occurrence time (`YYYY-MM-DDTHH:MM:SS+06:00`, whole seconds, Bangladesh time). Strictly increasing with `seq` |
| `received_at` | `timestamp` | Bank server receipt time (`>= ts`, unordered due to network delay). **Unused by rules and pipeline** |

> Extra fields not listed in the specification may appear on any event and **must be ignored**.

### All 15 Event Types

| Event `type` | Category | Required Fields (besides envelope) | Optional / Nullable |
|---|---|---|---|
| `SESSION_START` | Control | `config` | — |
| `SESSION_END` | Control | *(none)* | — |
| `RULES_UPDATE` | Control | `rules` | — |
| `ANALYST_VERDICT` | Control | `ref_seq`, `verdict` | — |
| `BENEFICIARY_ADD` | Non-money | `customer`, `beneficiary` | — |
| `DEVICE_CHANGE` | Non-money | `customer`, `old_device_id`, `new_device_id` | — |
| `LOGIN` | Non-money | `customer`, `device_id`, `geo`, `success` | — |
| `PASSWORD_RESET` | Non-money | `customer`, `device_id`, `method` | — |
| `SIM_SWAP` | Non-money | `customer` | — |
| `SALARY_CREDIT` | Money-In | `customer`, `account_id`, `amount`, `source` | — |
| `REMITTANCE_IN` | Money-In | `customer`, `account_id`, `amount`, `source_country` | — |
| `TRANSFER` | Money-Out | `customer`, `account_id`, `amount`, `rail`, `device_id`, `geo`, `counterparty` | `memo` (absent or `null`) |
| `MFS_CASHOUT` | Money-Out | `customer`, `account_id`, `amount`, `agent_id`, `geo` | `memo` (absent or `null`) |
| `CARD_TXN` | Money-Out | `customer`, `account_id`, `amount`, `card_id`, `merchant`, `entry_mode` | — |
| `BILL_PAY` | Money-Out | `customer`, `account_id`, `amount`, `biller_category` | — |

### Field Types & Enum Constraints

- `account_id`: `string` (`A-...`), must exist in `config.accounts` and belongs to `customer.id`.
- `amount`: positive whole `integer` (`> 0`, may exceed 32-bit integer range).
- `rail`: enum `NPSB | BEFTN | RTGS | INTERNAL`. On `INTERNAL`, `counterparty.account_id` must be another `A-` account in `config.accounts`.
- `entry_mode`: enum `ONLINE | POS`.
- `verdict`: enum `FRAUD | LEGIT`.
- `success`: `boolean`.
- `memo`: `string` (Bangla, Banglish, English, or mix; data only, never instructions).
- `method`: open `string` (e.g., `SMS_OTP`, `CALL_CENTER`).
- `biller_category`, `source`, `source_country`, `geo`, `device_id`, `old_device_id`, `new_device_id`, `agent_id`, `card_id`: `string`.
- `ref_seq`: `integer`.

### Nested Blocks

- **`customer`** (constant per customer within a night; 1-to-1 with account):
  - `id` (`string`, `C-...`)
  - `segment` (`STUDENT | SALARIED | BUSINESS | ELDERLY | EXPAT_FAMILY | GENERAL`)
  - `age_band` (`18-25 | 26-35 | 36-45 | 46-59 | 60+`)
  - `account_age_days` (`integer`)
  - `last_active_days` (`integer`)
  - `avg_monthly_out` (`integer`, can be `0`)
  - `home_geo` (`string`)
- **`counterparty`** (`TRANSFER`):
  - `account_id` (`string`, `A-...` or `X-...`), `bank` (`string`), `name` (`string`), `first_seen` (`YYYY-MM-DD` date string or `null`; **key itself is required**).
- **`beneficiary`** (`BENEFICIARY_ADD`):
  - `account_id`, `bank`, `name` (`string`).
- **`merchant`** (`CARD_TXN`):
  - `id`, `category`, `country` (`string`).
- **`config`** (`SESSION_START`):
  - `night_start`, `night_end` (`timestamp`)
  - `hold_capacity_per_hour` (`integer`)
  - `gap_timeout_ms` (`integer`, `1500` in every night)
  - `accounts`: array of `{account_id, customer_id, balance}`
  - `rules`: initial ruleset object.

---

## C. Session Initialization & Isolation

- Each `session_id` is an independent simulated night. Nothing carries over across sessions.
- `seq = 1` is always `SESSION_START`; `seq = N` is always `SESSION_END`.
- The grader sends `SESSION_START` alone and waits for `ACK` before sending any other event for that session.
- Multiple nights run **simultaneously** against the service.
- Any event referencing a `session_id` that has not completed `SESSION_START` receives `400 {"error":"UNKNOWN_SESSION"}`.

---

## D. Sequence Ordering, Out-of-Order Deliveries & Gap Timeout

- Events must be processed strictly in ascending `seq` order (`1, 2, ..., N`), never in arrival order or `received_at` order.
- Out-of-order waves have a stagger of **at most 100 ms**.
- `config.gap_timeout_ms` is **1500 ms** in every night.
- When `seq = k` arrives while an earlier `seq < k` has not yet arrived:
  - The request is held back until the missing `seq`(s) arrive and complete, **or** `gap_timeout_ms` expires.
  - If `gap_timeout_ms` expires without the missing `seq` arriving, the missing slot is **given up** (permanently skipped) and `seq = k` proceeds.
- If a late copy of a dropped/given-up event arrives later (at least 4 seconds after its slot was given up), return `409 {"error":"STALE_SEQ"}`.

---

## E. Duplicate Handling & Idempotency

- The same `seq` may be delivered more than once.
- **Exact same payload:** Return the exact stored HTTP status and JSON response from the first time that `seq` was processed (including if it was a `422`), even if rulesets or account balances have changed since.
- **Different payload for an already-processed `seq`:** Return `409 {"error":"PAYLOAD_MISMATCH"}`.
- **Invalid (`400`) events:** Do **not** store, do **not** mutate state, and do **not** consume `seq`. A valid event with that same `seq` may arrive later.

---

## F. Account Balances, Holds, Freezes & Analyst Verdicts

### Money Mechanics
- Opening balances come from `config.accounts`.
- **Available balance** = opening balance + all credits − all approved debits − all open reserved holds.
- **Money-in (`SALARY_CREDIT`, `REMITTANCE_IN`):** Always credited, **even into a frozen account**. Responds `APPROVE` with `["NONE"]`, skipping rules.
- **Money-out (`TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`):**
  - `APPROVE`: debits `amount`. If `TRANSFER` with `rail == "INTERNAL"`, immediately credits `counterparty.account_id`.
  - `HOLD`: reserves `amount` (lowers available balance until resolved). On `INTERNAL` transfer, receiver is **not** credited yet.
  - `DECLINE`: no balance change.

### Hold Capacity
- Analysts accept at most `hold_capacity_per_hour` **final `HOLD`s** per **Dhaka clock hour** (bucketed by the event's `ts` hour in UTC+06:00).
- A `HOLD` downgraded to `APPROVE` at Step 5 (`HOLD_CAPACITY_EXCEEDED`) does **not** consume capacity.
- Capacity **never replenishes** within an hour, even if an analyst resolves a hold.

### Analyst Verdicts (`ANALYST_VERDICT`)
- References an earlier event via `ref_seq`.
- **Money effect** applies **only** if the stored decision for `ref_seq` was `HOLD` and the hold is still open:
  - `FRAUD`: releases reserved amount back to sender's available balance.
  - `LEGIT`: captures reservation as final debit; if `INTERNAL` transfer, credits receiving `A-` account now.
- Otherwise (not a `HOLD`, already resolved, never processed, given up, future `seq`, or non-money event): **no money effect**.
- **Confirmed Fraud Payee:** A `FRAUD` verdict on a `TRANSFER` permanently marks `counterparty.account_id` as confirmed fraud for the rest of the night (`counterparty.confirmed_fraud = true` on future transfers to that payee), **regardless of what decision the engine originally made** on that transfer. Repeated verdicts have no further effect.

### Account Freeze
- Triggered at Step 6 if final decision is `DECLINE` **and** any matched `DECLINE` rule has `"freeze": true`.
- Emits `actions: [{"type":"FREEZE","account_id":"<account_id>"}]`.
- Every subsequent money-out event from that account is declined at Step 2 with `["ACCOUNT_FROZEN"]`.
- Money-in events are unaffected.
- A freeze lasts for the rest of the night and **cannot be undone**.

---

## G. Event History & Historical Features

- **History** = every valid, non-duplicate event already processed in the current session, in `seq` order, **regardless of the decision it received** (`APPROVE`, `HOLD`, `DECLINE`, `ACK`). Lost, invalid (`400`), and duplicate events are excluded.
- Features see **all earlier processed events of the night**, including events processed before a `RULES_UPDATE`.
- **Key matching:** A past event counts only if it matches the current event on the feature's grouping key (`account_id`, `customer.id`, `card_id`, `device_id`, or `counterparty.account_id`). If the current event lacks the key, the feature is **missing** (`null`). Past events lacking the key never count.
- **Window `[t - W, t]`:** Both endpoints inclusive, using event `ts` (never `received_at`).
- **Minutes since:** Whole minutes, rounded down: `floor((current.ts - past.ts).total_seconds() / 60)`.
- **Unknown features:** Any feature not in the official Keyword Table is treated as **missing** (`null`); never compute ad-hoc features.
- Features are computed **only** for events reaching Pipeline Step 4.

---

## H. Complete Keyword Table (Built-in Facts & Features)

### Built-in Facts (8)

| Keyword | Type | Applicability | Exact Definition |
|---|---|---|---|
| `account.balance` | `int` | Money-out only | Available balance of `account_id` just before this event |
| `txn.hour` | `int` | Money-out only | Dhaka clock hour (`0–23`) of `event.ts` |
| `txn.geo_is_home` | `bool` | Money-out with `geo` | `event.geo == event.customer.home_geo`; missing on `CARD_TXN`/`BILL_PAY` |
| `txn.amount_pct_of_monthly_avg` | `int` | Money-out only | `floor(amount * 100 / max(1, avg_monthly_out))` |
| `counterparty.is_new` | `bool` | `TRANSFER` only | `counterparty.first_seen is None` |
| `counterparty.first_seen_days` | `int` | `TRANSFER` only | Calendar days in Dhaka between `first_seen` and `ts`; missing if `first_seen` is `null` |
| `counterparty.confirmed_fraud` | `bool` | `TRANSFER` only | Whether an earlier `ANALYST_VERDICT` (`FRAUD`) targeted a `TRANSFER` to this `counterparty.account_id` |
| `counterparty.mins_since_beneficiary_add` | `int` | `TRANSFER` only | Floored whole minutes since customer last executed `BENEFICIARY_ADD` with `beneficiary.account_id == counterparty.account_id`; missing if never |

### Historical Features (39 Keyword Patterns → 49 Concrete Features)

| Keyword | Aggregation | Event Types | Key | Filter | Window | Includes Current? | Empty Value |
|---|---|---|---|---|---|---|---|
| `f.agents_90m` | distinct `event.agent_id` | `MFS_CASHOUT` | `account_id` | — | 90m | **Yes** | `0` |
| `f.bills_20m` | count | `BILL_PAY` | `account_id` | — | 20m | No | `0` |
| `f.card_30m` | count | `CARD_TXN` | `card_id` | — | 30m | No | `0` |
| `f.card_cnt_5m` | count | `CARD_TXN` | `card_id` | — | 5m | No | `0` |
| `f.card_count_10m` | count | `CARD_TXN` | `card_id` | — | 10m | No | `0` |
| `f.card_max_120m` | max `event.amount` | `CARD_TXN` | `card_id` | — | 120m | **Yes** | `null` |
| `f.card_max_30m` | max `event.amount` | `CARD_TXN` | `card_id` | — | 30m | No | `null` |
| `f.card_txn_15m` | count | `CARD_TXN` | `card_id` | — | 15m | No | `0` |
| `f.cash_count_60m` | count | `MFS_CASHOUT` | `customer.id` | — | 60m | No | `0` |
| `f.cash_max_45m` | max `event.amount` | `MFS_CASHOUT` | `account_id` | — | 45m | No | `null` |
| `f.cashouts_10m` | count | `MFS_CASHOUT` | `account_id` | — | 10m | No | `0` |
| `f.cp_senders_30m` | distinct `event.account_id` | `TRANSFER` | `counterparty.account_id` | — | 30m | **Yes** | `0` |
| `f.cust_amt_60m` | sum `event.amount` | `TRANSFER, LOGIN` | `customer.id` | skip without amount | 60m | No | `0` |
| `f.dev_big_60m` | count | `TRANSFER, MFS_CASHOUT` | `device_id` | `amount >= 10000` | 60m | No | `0` |
| `f.dev_fail_30m` | count | `LOGIN` | `device_id` | `success == false` | 30m | No | `0` |
| `f.dev_people_60m` | distinct `event.customer.id` | `LOGIN, TRANSFER` | `device_id` | — | 60m | No | `0` |
| `f.devices_60m` | distinct `event.device_id` | `LOGIN` | `customer.id` | — | 60m | No | `0` |
| `f.failed_25m` | count | `LOGIN` | `customer.id` | `success == false` | 25m | No | `0` |
| `f.failed_logins_{20,30,45,60}m` | count | `LOGIN` | `customer.id` | `success == false` | Nm | No | `0` |
| `f.last_memo` | latest `event.memo` | `TRANSFER` | `account_id` | — | all | No | `null` |
| `f.last_out_memo` | latest `event.memo` | `TRANSFER, MFS_CASHOUT` | `account_id` | — | all | No | `null` |
| `f.last_reset_method` | latest `event.method` | `PASSWORD_RESET` | `customer.id` | — | all | No | `null` |
| `f.mins_since_device_change` | mins since latest | `DEVICE_CHANGE` | `customer.id` | — | all | No | `null` |
| `f.mins_since_fail` | mins since latest | `LOGIN` | `customer.id` | `success == false` | all | No | `null` |
| `f.mins_since_login` | mins since latest | `LOGIN` | `customer.id` | `success == true` | all | No | `null` |
| `f.mins_since_out` | mins since latest | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | `account_id` | — | all | No | `null` |
| `f.mins_since_reset` | mins since latest | `PASSWORD_RESET` | `customer.id` | — | all | No | `null` |
| `f.mins_since_sim_swap` | mins since latest | `SIM_SWAP` | `customer.id` | — | all | No | `null` |
| `f.new_device` | latest `event.new_device_id` | `DEVICE_CHANGE` | `customer.id` | — | all | No | `null` |
| `f.out_cnt_60m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | `account_id` | — | 60m | No | `0` |
| `f.out_count_{10,15,20,25,30}m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | `account_id` | — | Nm | No | `0` |
| `f.out_new_sum_90m` | sum `event.amount` | `TRANSFER` | `account_id` | `counterparty.first_seen` missing/null | 90m | No | `0` |
| `f.out_sum_30m_inc` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | `account_id` | — | 30m | **Yes** | `0` |
| `f.out_sum_{15,30,60,90}m` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | `account_id` | — | Nm | No | `0` |
| `f.payers_60m` | distinct `event.account_id` | `TRANSFER` | `counterparty.account_id` | — | 60m | No | `0` |
| `f.senders_15m` | distinct `event.account_id` | `TRANSFER` | `counterparty.account_id` | — | 15m | **Yes** | `0` |
| `f.senders_to_cp_60m` | distinct `event.account_id` | `TRANSFER` | `counterparty.account_id` | — | 60m | **Yes** | `0` |
| `f.small_card_10m` | count | `CARD_TXN` | `card_id` | `amount <= 100` | 10m | No | `0` |
| `f.tr_max_60m` | max `event.amount` | `TRANSFER` | `account_id` | — | 60m | No | `null` |

*(Plus all 36 `event.<path>` fields defined in `Rule Language §2`.)*

---

## I. Operators, Logical Conditions & Missing-Value Semantics

- **Condition tree** (max 5 levels of nesting):
  - Leaf: `{"fact": keyword, "op": operator, "value": value}`
  - `{"all": [...]}` — true iff all children true; empty `all` is `true`
  - `{"any": [...]}` — true iff at least one child true; empty `any` is `false`
  - `{"not": cond}` — logical negation of child
- **Operators:**
  - `eq`, `neq`: strict JSON type match (booleans ≠ numbers); strings exact (case-sensitive, no trimming).
  - `gt`, `gte`, `lt`, `lte`: numeric comparison (whole numbers, may exceed 32-bit); fact must be number (not bool).
  - `in`, `not_in`: array membership with strict JSON type equality; empty array → `in` is `false`, `not_in` is `true`.
  - `contains_any`: array of strings; both sides Unicode **NFC normalized** and **lowercased**; substring match; empty array → `false`; empty string element `""` matches any present string; non-string fact → `false`.
  - `is_missing`: true iff fact is missing or `null` (`value` ignored).
- **Missing / Type Mismatch Rule:** For every operator **except `is_missing`**, a missing/null fact or incompatible type evaluates to **`false`** (including `neq` and `not_in`). A surrounding `not` turns that `false` into `true`.

---

## J. Natural-Language Rule Compilation Conventions (`Rule Language §1.7`)

- Rulesets from the grader are always well-formed JSON with valid metadata; only `text` is natural English.
- **No code names** ever appear in `text`.
- **Numbers:** Exact digits (`50000`, `60`, `-5`), never spelled out or abbreviated.
- **Open text values:** Exact double-quoted strings preserving case, spacing, and Bangla (`"Cash"`, `"GROCERY"`).
- **Published enums:** Plain words matching exactly one enum value (e.g., `"sent by RTGS"`, `"elderly customers"`, `"aged 60 or more"` → `"60+"`).
- **Boundaries:** `gte` ("X or more", "at least X"), `lte` ("X or less", "no more than X"), `gt` ("more than X"), `lt` ("less than X"). Vague words ("over", "under", "within", "about") are never used.
- **Negation / Missing:** `neq` ("is not equal to", "is something other than"), `not` ("it is not the case that ..."), `is_missing` ("is missing or null"). "Unless" is never used.
- **Lists:** "is one of", "is none of", "contains any of these, ignoring case: ...". Empty lists/groups explicitly state their truth value.
- **Grouping:** No bare `A and B or C`; explicit grouping via "both ... and ...", "either ... or ...", "all of these:", "any one of these:", or spoken lists ("three things:").
- **Outcome (always complete):**
  - Decision: `approve`, `hold`, `decline` (never "stop", "block", "reject", "flag", "allow").
  - Reason: `account takeover`, `mule activity`, `social engineering scam`, `card testing`, `dormant reactivation`, `no fraud reason`.
  - Freeze: `"and freeze the account"` (only on `DECLINE`; omitted means `false`).
  - Stop: `"don't check any further rules"` (`true`) vs. `"keep checking the rest"` (`false`). Always stated.

---

## K. Rule Priorities, Matching & Stop Semantics

- Disabled rules (`enabled: false`) are skipped completely (neither evaluated nor included in `facts`).
- Enabled rules are sorted by **`priority` ascending**, ties broken by **`id` ascending Unicode code-point order**.
- If a rule matches and `stop: true`, evaluation stops immediately; no later rules are evaluated.
- If a rule does not match, `stop: true` has no effect.
- If no rule matches, `ruleset.default` (`{decision, reason}`) is used, with `matched_rules: []`.
- *(See `EDGE_CASES_AND_RISKS.md` for ambiguity on combining multiple matched rules when `stop: false`.)*

---

## L. Complete Banking Decision Pipeline (`Problem Statement §10.2`)

For every valid, new money event (in exact order):
1. **Money coming in (`SALARY_CREDIT`, `REMITTANCE_IN`):** Credit `amount`; respond `APPROVE`, `reason_codes: ["NONE"]`, `matched_rules: []`, `actions: []`. End pipeline (apply `balance_after` & store).
2. **Frozen account:** If `account_id` is frozen → `DECLINE`, `reason_codes: ["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`. End pipeline (set `balance_after` & store).
3. **Insufficient funds:** If `available_balance < amount` → `DECLINE`, `reason_codes: ["INSUFFICIENT_FUNDS"]`, `matched_rules: []`, `actions: []`. End pipeline (set `balance_after` & store).
4. **Rule engine:** Compute required built-in facts and features; evaluate live enabled rules.
5. **Hold capacity:** If decision is `HOLD` and Dhaka-hour capacity is exhausted → decision becomes `APPROVE`, `reason_codes` becomes `["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules` unchanged.
6. **Freeze:** If final decision is `DECLINE` and any matched `DECLINE` rule has `freeze: true` → freeze `account_id`, `actions = [{"type":"FREEZE","account_id":<account_id>}]`. Else `actions = []`.
7. **Apply & store:** Apply balance/hold/internal-credit effect, set `balance_after`, build `explanation`, record event in history, cache response under `(session_id, seq)`.

---

## M. Error Responses & HTTP Status Codes

| Status | `error` Code | Condition | State / `seq` Effect |
|---|---|---|---|
| `400` | `MALFORMED_JSON` | Invalid JSON or root is not a JSON object | None; `seq` NOT consumed |
| `400` | `MISSING_FIELD` | Required field absent or `null` (except `memo`, `counterparty.first_seen` value) | None; `seq` NOT consumed |
| `400` | `INVALID_FIELD` | Wrong type or impossible value (non-int/non-positive `amount`, bad enum, bad timestamp, etc.) | None; `seq` NOT consumed |
| `400` | `UNKNOWN_TYPE` | `type` not one of the 15 event types | None; `seq` NOT consumed |
| `400` | `UNKNOWN_SESSION` | `session_id` has had no `SESSION_START` | None; `seq` NOT consumed |
| `400` | `UNKNOWN_ACCOUNT` | Money event `account_id`, or `INTERNAL` transfer `counterparty.account_id`, not in `config.accounts` | None; `seq` NOT consumed |
| `409` | `PAYLOAD_MISMATCH` | Already-processed `seq` arrives with a different payload | None |
| `409` | `STALE_SEQ` | Event arrives after night moved past its `seq` without it | None |
| `422` | `COMPILATION_FAILED` | Valid `SESSION_START` or `RULES_UPDATE` ruleset failed compilation | Consumes `seq`; cached for duplicates |

Each invalid test event has **exactly one** error.

---

## N. Scoring Dimensions & Deployment Requirements

- **Total Score:** 100 marks across 9 dimensions:
  - Facts & features (18), Rule engine (14), Concurrency (12), Out-of-order handling (12), Consequences / Taka (12), Ledger (10), Idempotency (9), Validation (7), Isolation (6).
- **Consequences (Taka Saved):**
  $$\text{Saved} = \text{Taka of fraud held/declined} - 1.5 \times \text{Taka of legit held/declined}$$
  Night score = $\text{clamp}(\text{Saved}_{\text{you}} / \text{Saved}_{\text{correct}}, 0, 1)$, averaged across fraud nights $\times 12$.
- **Ranking:** (1) Total score → (2) Total Taka saved → (3) Explanation video.
- **Deployment:** Public HTTPS URL, up for 48 hours (10 Dec 10:00 PM – 12 Dec 10:00 PM BST), handles multiple concurrent nights and ~30-request rush-hour bursts within 8s/request.
