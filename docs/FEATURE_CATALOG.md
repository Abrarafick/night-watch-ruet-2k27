# Night Watch — Complete Official Feature & Built-in Fact Catalog

> **Source of Truth:** `Night_Watch_Rule_Language.pdf` (§1.5, §1.6, and §2 Keyword Table, pp. 5–6, 11–15).

This catalog lists **every** official built-in fact (8) and **every** official historical feature (39 patterns expanding to **49 concrete `f.*` keywords**) with zero omissions.

---

## 1. Global Computation Rules

1. **History:** Every valid, non-duplicate event already processed in the same `session_id`, in `seq` order, **whatever decision it got** (`APPROVE`, `HOLD`, `DECLINE`, `ACK`). Lost, invalid (`400`), `422`, and duplicate events are excluded.
2. **Cross-Ruleset Visibility:** Features see all earlier processed events of the night, including events from before any `RULES_UPDATE`.
3. **Session Isolation:** History is strictly scoped to `session_id`.
4. **Timestamps:** All windows and `mins_since` calculations use `event.ts` (never `received_at`).
5. **Inclusive Window `[t - W, t]`:** Both lower (`t - W`) and upper (`t`) boundaries are inclusive.
6. **Minutes-Since Rounding:** Whole minutes, rounded down (`floor((current.ts - past.ts) / 60)`).
7. **Grouping Key:** If the current event lacks the feature's grouping key, the feature is **missing (`null`)**. Past events lacking the key never count.
8. **Current Event Inclusion:** When `Includes Current = Yes`, the current event counts **if and only if it qualifies** (matches the feature's event types and filter).
9. **Distinct Value Semantics:** Values of different JSON types differ (e.g., `1` ≠ `true`).
10. **Response `facts` Object:** Must include every built-in fact and `f.*` feature referenced by any **enabled** rule of the live ruleset (`null` if missing). Must **exclude** `event.*` fields, disabled rules' facts, unread features, and unknown names.

---

## 2. Built-in Facts (8)

| Keyword | Return Type | Applicability | Exact Official Definition | Missing When |
|---|---|---|---|---|
| `account.balance` | `int` | Money-out events only | Available balance (`posted - reserved`) of `account_id` just before this event | Non-money-out event |
| `txn.hour` | `int` | Money-out events only | Hour shown by a clock in Dhaka (`UTC+06:00`), `0–23`, when the event happened | Non-money-out event |
| `txn.geo_is_home` | `bool` | Money-out events carrying `geo` (`TRANSFER`, `MFS_CASHOUT`) | `event.geo == event.customer.home_geo` | Event does not carry `geo` (`CARD_TXN`, `BILL_PAY`, non-money) |
| `txn.amount_pct_of_monthly_avg` | `int` | Money-out events only | `floor(amount * 100 / max(1, avg_monthly_out))` (exact integer division) | Non-money-out event |
| `counterparty.is_new` | `bool` | `TRANSFER` only | `event.counterparty.first_seen is None` | Any non-`TRANSFER` event |
| `counterparty.first_seen_days` | `int` | `TRANSFER` only | Calendar days ago in Dhaka (`UTC+06:00`) when customer first paid this payee (`ts_dhaka.date() - first_seen`) | Non-`TRANSFER` or `first_seen is None` |
| `counterparty.confirmed_fraud` | `bool` | `TRANSFER` only | Whether analysts confirmed this `counterparty.account_id` as a fraudster (`ANALYST_VERDICT` `FRAUD` on an earlier `TRANSFER` to it) | Any non-`TRANSFER` event |
| `counterparty.mins_since_beneficiary_add` | `int` | `TRANSFER` only | Whole minutes (rounded down) since this customer last executed `BENEFICIARY_ADD` with `beneficiary.account_id == counterparty.account_id` | Non-`TRANSFER` or never added |

---

## 3. Historical Features (49 Concrete `f.*` Keywords)

| # | Keyword | Return Type | Aggregation | Event Types | Filter | Grouping Key | Window | Includes Current? | Default When Empty |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `f.agents_90m` | `int` | distinct `event.agent_id` | `MFS_CASHOUT` | — | `account_id` | 90m | **Yes** | `0` |
| 2 | `f.bills_20m` | `int` | count | `BILL_PAY` | — | `account_id` | 20m | No | `0` |
| 3 | `f.card_30m` | `int` | count | `CARD_TXN` | — | `card_id` | 30m | No | `0` |
| 4 | `f.card_cnt_5m` | `int` | count | `CARD_TXN` | — | `card_id` | 5m | No | `0` |
| 5 | `f.card_count_10m` | `int` | count | `CARD_TXN` | — | `card_id` | 10m | No | `0` |
| 6 | `f.card_max_120m` | `int \| null` | max `event.amount` | `CARD_TXN` | — | `card_id` | 120m | **Yes** | `null` |
| 7 | `f.card_max_30m` | `int \| null` | max `event.amount` | `CARD_TXN` | — | `card_id` | 30m | No | `null` |
| 8 | `f.card_txn_15m` | `int` | count | `CARD_TXN` | — | `card_id` | 15m | No | `0` |
| 9 | `f.cash_count_60m` | `int` | count | `MFS_CASHOUT` | — | `customer.id` | 60m | No | `0` |
| 10 | `f.cash_max_45m` | `int \| null` | max `event.amount` | `MFS_CASHOUT` | — | `account_id` | 45m | No | `null` |
| 11 | `f.cashouts_10m` | `int` | count | `MFS_CASHOUT` | — | `account_id` | 10m | No | `0` |
| 12 | `f.cp_senders_30m` | `int` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 30m | **Yes** | `0` |
| 13 | `f.cust_amt_60m` | `int` | sum `event.amount` (skip missing) | `TRANSFER, LOGIN` | — | `customer.id` | 60m | No | `0` |
| 14 | `f.dev_big_60m` | `int` | count | `TRANSFER, MFS_CASHOUT` | `event.amount >= 10000` | `device_id` | 60m | No | `0` |
| 15 | `f.dev_fail_30m` | `int` | count | `LOGIN` | `event.success == false` | `device_id` | 30m | No | `0` |
| 16 | `f.dev_people_60m` | `int` | distinct `event.customer.id` | `LOGIN, TRANSFER` | — | `device_id` | 60m | No | `0` |
| 17 | `f.devices_60m` | `int` | distinct `event.device_id` | `LOGIN` | — | `customer.id` | 60m | No | `0` |
| 18 | `f.failed_25m` | `int` | count | `LOGIN` | `event.success == false` | `customer.id` | 25m | No | `0` |
| 19 | `f.failed_logins_20m` | `int` | count | `LOGIN` | `event.success == false` | `customer.id` | 20m | No | `0` |
| 20 | `f.failed_logins_30m` | `int` | count | `LOGIN` | `event.success == false` | `customer.id` | 30m | No | `0` |
| 21 | `f.failed_logins_45m` | `int` | count | `LOGIN` | `event.success == false` | `customer.id` | 45m | No | `0` |
| 22 | `f.failed_logins_60m` | `int` | count | `LOGIN` | `event.success == false` | `customer.id` | 60m | No | `0` |
| 23 | `f.last_memo` | `str \| null` | latest `event.memo` | `TRANSFER` | — | `account_id` | all | No | `null` |
| 24 | `f.last_out_memo` | `str \| null` | latest `event.memo` | `TRANSFER, MFS_CASHOUT` | — | `account_id` | all | No | `null` |
| 25 | `f.last_reset_method` | `str \| null` | latest `event.method` | `PASSWORD_RESET` | — | `customer.id` | all | No | `null` |
| 26 | `f.mins_since_device_change` | `int \| null` | mins since latest | `DEVICE_CHANGE` | — | `customer.id` | all | No | `null` |
| 27 | `f.mins_since_fail` | `int \| null` | mins since latest | `LOGIN` | `event.success == false` | `customer.id` | all | No | `null` |
| 28 | `f.mins_since_login` | `int \| null` | mins since latest | `LOGIN` | `event.success == true` | `customer.id` | all | No | `null` |
| 29 | `f.mins_since_out` | `int \| null` | mins since latest | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | all | No | `null` |
| 30 | `f.mins_since_reset` | `int \| null` | mins since latest | `PASSWORD_RESET` | — | `customer.id` | all | No | `null` |
| 31 | `f.mins_since_sim_swap` | `int \| null` | mins since latest | `SIM_SWAP` | — | `customer.id` | all | No | `null` |
| 32 | `f.new_device` | `str \| null` | latest `event.new_device_id` | `DEVICE_CHANGE` | — | `customer.id` | all | No | `null` |
| 33 | `f.out_cnt_60m` | `int` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 60m | No | `0` |
| 34 | `f.out_count_10m` | `int` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 10m | No | `0` |
| 35 | `f.out_count_15m` | `int` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 15m | No | `0` |
| 36 | `f.out_count_20m` | `int` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 20m | No | `0` |
| 37 | `f.out_count_25m` | `int` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 25m | No | `0` |
| 38 | `f.out_count_30m` | `int` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 30m | No | `0` |
| 39 | `f.out_new_sum_90m` | `int` | sum `event.amount` (skip missing) | `TRANSFER` | `counterparty.first_seen` missing/null | `account_id` | 90m | No | `0` |
| 40 | `f.out_sum_30m_inc` | `int` | sum `event.amount` (skip missing) | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 30m | **Yes** | `0` |
| 41 | `f.out_sum_15m` | `int` | sum `event.amount` (skip missing) | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 15m | No | `0` |
| 42 | `f.out_sum_30m` | `int` | sum `event.amount` (skip missing) | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 30m | No | `0` |
| 43 | `f.out_sum_60m` | `int` | sum `event.amount` (skip missing) | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 60m | No | `0` |
| 44 | `f.out_sum_90m` | `int` | sum `event.amount` (skip missing) | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 90m | No | `0` |
| 45 | `f.payers_60m` | `int` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 60m | No | `0` |
| 46 | `f.senders_15m` | `int` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 15m | **Yes** | `0` |
| 47 | `f.senders_to_cp_60m` | `int` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 60m | **Yes** | `0` |
| 48 | `f.small_card_10m` | `int` | count | `CARD_TXN` | `event.amount <= 100` | `card_id` | 10m | No | `0` |
| 49 | `f.tr_max_60m` | `int \| null` | max `event.amount` | `TRANSFER` | — | `account_id` | 60m | No | `null` |
