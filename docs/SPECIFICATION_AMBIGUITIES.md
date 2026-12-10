# Night Watch — Specification Ambiguities

> **Documents Cross-Checked:**
> - `Night_Watch_Problem_Statement.pdf`
> - `Night_Watch_Rule_Language.pdf`
> - `Night_Watch_Night_0.json`

This document isolates behaviors that are **not unambiguously defined** in the official documents. Official facts are separated strictly from engineering assumptions implemented in code (and isolated in dedicated components such as `app/engine/outcome_resolver.py`).

---

## 1. Combining Multiple Matching Rules with Conflicting Decisions (`stop: false`)

- **Official Specification:**
  - Enabled rules are evaluated in `(priority ASC, id code-point ASC)` order (`Rule Language §1.2`).
  - A matching rule with `stop: true` stops further evaluation; `stop: false` continues evaluating remaining rules (`Rule Language §1.2`).
  - `matched_rules` lists all matched rule IDs in evaluation order (`Problem Statement §8.2`).
  - Step 6 states: *"The final decision is DECLINE and any matched DECLINE rule has `freeze: true`"* (`Problem Statement §10.2`), confirming multiple rules (including `DECLINE` and non-`DECLINE` rules) may match on one event.
  - Night 0 (`Night_Watch_Night_0.json`, seq 6) only matches a single rule (`R-ATO-03`), so it does not demonstrate a multi-match conflict.
- **Undocumented Behavior:** Neither PDF explicitly specifies how the final `decision` is chosen when multiple matching rules emit different decisions (e.g., `HOLD` followed by `APPROVE`, or `DECLINE` followed by `HOLD`).
- **Isolated Engineering Assumption (`app/engine/outcome_resolver.py`):** Severity precedence `DECLINE > HOLD > APPROVE` (most restrictive decision wins). This is **not** claimed as an official rule; it is isolated in `OutcomeResolver` so it can be changed in one place if organizers specify first-match or last-match precedence.

---

## 2. `reason_codes` Deduplication and `NONE` Filtering on Multiple Matches

- **Official Specification:** `reason_codes` is *"From the matched rules, or one system code from the pipeline. Order matters. `["NONE"]` when there is nothing to report."* (`Problem Statement §8.2`).
- **Undocumented Behavior:** The documents do not state whether duplicate reason codes from two matching rules (e.g., two `ACCOUNT_TAKEOVER` rules) are deduplicated or repeated, nor whether `NONE` from one matching rule is suppressed when another matching rule reports a fraud reason.
- **Isolated Engineering Assumption (`app/engine/outcome_resolver.py`):** Preserve first-seen evaluation order, deduplicate identical codes, and drop `"NONE"` whenever at least one fraud-family reason is present (emitting `["NONE"]` only if all matched reasons are `"NONE"`).

---

## 3. Response `facts` When an Earlier `stop: true` Rule Short-Circuits

- **Official Specification:** *"Every response that reached the rule engine carries the value of every feature and every built-in fact that an enabled rule of the live ruleset reads, computed for this event, with `null` for a missing value."* (`Problem Statement §8.2`).
- **Subtlety:** In Night 0 (`seq 6`), `R-ATO-02` (`stop: true`) did **not** match, so both `R-ATO-02` and `R-ATO-03` were evaluated and all 4 of their facts appear in `facts`. The PDF does not show an example where a `stop: true` rule *does* match while a later enabled rule reads a different feature.
- **Engineering Implementation (`app/engine/rule_evaluator.py`):** Following the literal wording of §8.2, `facts` includes every built-in fact and `f.*` feature referenced by **all enabled rules in the live ruleset**, even if an earlier `stop: true` rule matched.

---

## 4. Multi-Slot Gap Timeout Behavior

- **Official Specification:** `config.gap_timeout_ms = 1500` ms, OOO wave stagger ≤ 100 ms, late dropped copy arrives ≥ 4 s after its slot was given up, HTTP timeout = 8 s (`Problem Statement §6.2`).
- **Undocumented Behavior:** When multiple consecutive sequences are dropped (e.g., `seq 2` and `seq 3` both missing while `seq 4` arrives), the PDF does not state whether the 1500 ms timer runs once for the gap or once per missing sequence.
- **Engineering Implementation (`app/engine/sequencer.py`):** A single shared 1500 ms timer per gap advances `next_expected_seq` to `min(pending)` when it expires, guaranteeing bounded latency well within the 8-second HTTP timeout.
