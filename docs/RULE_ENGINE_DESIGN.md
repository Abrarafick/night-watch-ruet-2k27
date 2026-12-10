# Night Watch — Rule Engine & Deterministic Compiler Design

## 1. Feasibility Analysis: Deterministic Parser vs. Runtime LLM

### Can the documented English rule language be compiled deterministically?
**Yes — with high confidence**, provided the compiler is built around a **structured multi-stage pipeline** rather than brittle whole-sentence regexes.

Why it is deterministically feasible (`Rule Language §1.7`):
1. **Closed Vocabulary:** Every valid fact, built-in fact, feature, event type, operator, and outcome maps to a finite, published Keyword Table (`§2`: 12 event types, 36 event fields, 8 built-in facts, 49 concrete features, 12 outcome keywords).
2. **Strict Boundary & Operator Phrasing:**
   - Numbers are always exact digits (`50000`, `60`, `-5`).
   - Open-text values are always in double quotes (`"Cash"`, `"GROCERY"`).
   - Comparators never use vague words ("over", "under", "within", "about"); only exact forms ("X or more", "at least X", "X or less", "no more than X", "more than X", "less than X", "is not equal to", "is something other than", "is one of", "is none of", "contains any of these, ignoring case:", "is missing or null").
   - Boolean grouping never uses ambiguous bare `A and B or C`; it always uses explicit markers ("both ... and ...", "either ... or ...", "all of these:", "any one of these:", "three things:").
   - Outcomes always contain exact decision words (`approve`, `hold`, `decline`), exact reason phrases, optional `"freeze the account"`, and exact stop phrases (`"don't check any further rules"` / `"keep checking the rest"`).
3. **Performance & Reliability:**
   - Compiling happens synchronously inside `SESSION_START` and `RULES_UPDATE` under an **8-second** timeout (and may have many rules per ruleset).
   - A deterministic Python compiler runs in **< 5 ms per ruleset**, has zero external API latency/quota/outage risk during the 48-hour evaluation window, and is 100% reproducible.
   - **Transaction decisions never invoke an LLM at runtime.**

### Risk Mitigation for Free-Form Phrasing Variations
Because `Rule Language §1.7` notes that *"the wording is free, and it changes from rule to rule... outcome first or last, in one sentence or two"*, the deterministic compiler must NOT rely on rigid full-sentence templates. Instead, it must decompose each rule into independent, order-agnostic stages:
1. **Outcome & Stop Extractor** (locates and strips the outcome/stop clause regardless of whether it appears at the start, end, or in a second sentence).
2. **Condition Tree Parser** (parses nested `all`/`any`/`not` grouping constructs up to 5 levels deep into a boolean AST).
3. **Atomic Clause Linker** (normalizes each leaf clause into `{fact, op, value}` using a declarative **Keyword Descriptor Registry** with semantic attribute matching: entity + event-type set + aggregation type + window minutes + filter + includes-current flag).

*(Optional Fallback Note: If during testing we find phrasing patterns beyond deterministic coverage, an optional, strictly schema-validated fallback could be considered ONLY at compile time — never at transaction evaluation time — and only after exhaustive deterministic grammar engineering. The primary architecture is 100% deterministic.)*

---

## 2. Compiled Rule Intermediate Representation (IR)

```python
# Conceptual IR (stored as JSONB in compiled_rules)
{
  "id": "R-ATO-02",
  "priority": 10,
  "enabled": True,
  "when": {
    "all": [
      {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
      {"fact": "counterparty.is_new", "op": "eq", "value": True},
      {"any": [
        {"fact": "event.amount", "op": "gte", "value": 50000},
        {"fact": "f.out_count_10m", "op": "gte", "value": 1}
      ]}
    ]
  },
  "then": {
    "decision": "DECLINE",
    "reason": "ACCOUNT_TAKEOVER",
    "freeze": True
  },
  "stop": True,
  "referenced_facts": [
    "f.mins_since_sim_swap",
    "counterparty.is_new",
    "f.out_count_10m"
  ]
}
```

- `referenced_facts` collects every leaf `fact` in `when` that is a **built-in fact** or **`f.*` feature** (excluding `event.*` fields and unknown/undefined keywords).

---

## 3. Deterministic Compiler Pipeline (4 Stages)

### Stage 1: Preprocessing & Quoted Literal Protection
- Protect double-quoted strings (`"..."`, including Bangla/Unicode/punctuation/commas inside quotes) by replacing them with indexed tokens (`__STR_0__`, `__STR_1__`) before punctuation/clause splitting.
- Preserve exact case, spacing, and Unicode characters inside protected literals.

### Stage 2: Outcome & Stop Extraction
Extract and strip the outcome segment from the rule text:
- **Stop flag (required):**
  - `stop = True`: matches `"don't check any further rules"` / `"do not check any further rules"`.
  - `stop = False`: matches `"keep checking the rest"`.
- **Freeze flag (optional, only on `DECLINE`):**
  - `freeze = True`: matches `"freeze the account"`. Default `False`.
- **Decision (required):**
  - `DECLINE`: `"decline it"` / `"decline"`
  - `HOLD`: `"hold it"` / `"hold"` (optionally followed by `"for the analysts"`)
  - `APPROVE`: `"approve it"` / `"approve"`
- **Reason (required):**
  - `"account takeover"` → `ACCOUNT_TAKEOVER`
  - `"mule activity"` → `MULE_ACTIVITY`
  - `"social engineering scam"` → `SOCIAL_ENGINEERING_SCAM`
  - `"card testing"` → `CARD_TESTING`
  - `"dormant reactivation"` → `DORMANT_REACTIVATION`
  - `"no fraud reason"` → `NONE`
- **Condition Isolation:**
  - Supports **condition-first** (`"If <COND>, then <OUTCOME>."`) and **outcome-first** (`"<OUTCOME> when <COND>."` / `"<OUTCOME> if <COND>."`), as well as 2-sentence forms where stop is in sentence 2 (`"Once that matches, don't check any further rules."`).

### Stage 3: Recursive Boolean Group Parser (`all` / `any` / `not`)
Parses the isolated condition text into a tree (max depth 5):
- **Empty groups:**
  - `"all of an empty list of conditions"` → `{"all": []}` (always `True`)
  - `"any of an empty list of conditions"` → `{"any": []}` (always `False`)
- **Negation (`not`):**
  - `"it is not the case that <SUB>"` → `{"not": parse(SUB)}`
- **Explicit Grouping Constructs:**
  - `"all of these:"` / `"<N> things come together:"` / `"<N> things:"` / `"both <A> and <B>"` → `{"all": [...]}`
  - `"any one of these:"` / `"any of these:"` / `"either <A> or <B>"` → `{"any": [...]}`
  - Top-level conjunction/disjunction split respecting nested `both...and`, `either...or`, `all of these:`, `any of these:`, and `"on top of both of those"` / `"and also"`.
- **Validation:** Every leaf must be a non-empty atomic comparison; reject ambiguous or unparsed fragments with `CompilationError` (`422`).

### Stage 4: Atomic Clause → `{fact, op, value}` Semantic Linker
1. **Operator & Value Extraction:**
   - `is_missing`: `"is missing or null"` → `{"op": "is_missing", "value": None}`.
   - `contains_any`: `"contains any of these, ignoring case:"` → extract list of quoted strings (or empty list).
   - `in` / `not_in`: `"is one of"` / `"is none of"` (including `"one of an empty list of values"`) → extract typed list of elements.
   - `neq`: `"is not equal to"` / `"is something other than"`.
   - `gte`: `"X or more"` / `"at least X"`.
   - `lte`: `"X or less"` / `"no more than X"`.
   - `gt`: `"more than X"`.
   - `lt`: `"less than X"`.
   - `eq`: `"is equal to"` / `"equals"` / `"is"` / implicit boolean phrases (e.g., `"it's a transfer to a payee they have never paid before"` → `{"fact": "counterparty.is_new", "op": "eq", "value": True}`; `"sent by RTGS"` → `{"fact": "event.rail", "op": "eq", "value": "RTGS"}`).
2. **Strict Type Parsing for `value`:**
   - Explicit type overrides (§1.7): `"the number 1"` → `int(1)`, `"the string \"7000\""` → `str("7000")`, `"true"` / `"false"` → `bool`, `"null"` → `None`.
   - Quoted string tokens → `str`.
   - Unquoted integer digits (including negative like `-5`, arbitrary precision) → `int`.
   - Published enum synonyms → exact uppercase enum string (e.g., `"elderly"` → `"ELDERLY"`, `"aged 60 or more"` → `"60+"`, `"online"` → `"ONLINE"`).
3. **Keyword Linking (Semantic Descriptor Table):**
   - Each of the 49 `f.*` features, 8 built-in facts, and 36 `event.*` fields is registered with its exact semantic signature:
     - **Category:** `count`, `sum`, `max`, `distinct`, `latest`, `mins_since`, `builtin`, `event_field`
     - **Target Event Types:** e.g., `{TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY}` (note: outgoing payments always name all four kinds)
     - **Key:** `account_id`, `customer.id`, `card_id`, `device_id`, `counterparty.account_id`
     - **Window (minutes):** exact `N` (e.g., `10`, `15`, `20`, `25`, `30`, `45`, `60`, `90`, `120`, or `None`)
     - **Filter:** e.g., `success == false`, `amount >= 10000`, `amount <= 100`, `first_seen is null`
     - **Includes Current:** `True` vs `False` (distinguishes `f.out_sum_30m_inc` from `f.out_sum_30m`, and `f.senders_to_cp_60m` from `f.payers_60m`)
   - If the clause describes a valid concept that **does not exist** in the Keyword Table (e.g., `"risk score"` or `"in the 40 minutes before"` when only 30/45/60 exist), link it to a sentinel unknown keyword (`"unknown.<slug>"`). Per `Rule Language §1.6 item 5`, this evaluates as **missing** (`null`) at runtime and is NOT graded in `facts`.

---

## 4. Rule Evaluation Semantics

### 4.1 Fact Resolution
For a money-out event reaching Pipeline Step 4:
1. Collect the union of `referenced_facts` across all **enabled** rules in the active ruleset.
2. Compute every built-in fact and `f.*` feature in that union once and store in `computed_facts: dict[str, Any]` (using `None` for missing values).
3. When evaluating a leaf `{"fact": f, "op": op, "value": v}`:
   - If `f` starts with `"event."`: resolve dotted path directly on the current event JSON (`None` if absent or `null`; `""` is present).
   - Else if `f` is in `computed_facts`: use `computed_facts[f]`.
   - Else: fact is missing (`None`).

### 4.2 Strict Operator Evaluation
```python
def is_strict_int(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)

def json_strict_equal(a, b) -> bool:
    if type(a) is not type(b):
        return False
    return a == b
```

| Operator | Exact Python Semantics |
|---|---|
| `is_missing` | `fact_val is None` |
| `eq` | `fact_val is not None and json_strict_equal(fact_val, target)` |
| `neq` | `fact_val is not None and type(fact_val) is type(target) and fact_val != target` *(false if missing or type mismatch)* |
| `gt / gte / lt / lte` | `is_strict_int(fact_val) and is_strict_int(target)` and numeric comparison |
| `in` | `fact_val is not None and isinstance(target, list) and any(json_strict_equal(fact_val, el) for el in target)` |
| `not_in` | `fact_val is not None and isinstance(target, list) and all(not json_strict_equal(fact_val, el) for el in target)` |
| `contains_any` | `isinstance(fact_val, str) and isinstance(target, list)` and `any(unicodedata.normalize("NFC", el).lower() in unicodedata.normalize("NFC", fact_val).lower() for el in target if isinstance(el, str))` |

### 4.3 Rule Ordering & Execution
1. Filter active ruleset to `enabled == True`.
2. Sort by `(rule.priority, rule.id)` (Python string comparison uses Unicode code-point order).
3. Iterate in sorted order:
   - Evaluate `rule.when`.
   - If `True`: record `rule.id` in `matched_rules`, record `rule.then`, and if `rule.stop` is `True`, `break`.
4. If `matched_rules` is empty:
   - `decision = ruleset.default.decision`
   - `reason_codes = [ruleset.default.reason]`
   - `freeze = False`
5. If one or more rules matched:
   - Combine decisions and `reason_codes` *(see `EDGE_CASES_AND_RISKS.md` §1.1 regarding multi-match decision precedence)*.
   - `freeze = (final_decision == "DECLINE") and any(r.decision == "DECLINE" and r.freeze for r in matched)`.
