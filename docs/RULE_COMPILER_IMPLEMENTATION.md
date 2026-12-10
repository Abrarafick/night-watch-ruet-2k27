# Night Watch — Deterministic Rule Compiler Implementation

> **Package:** `app/engine/rule_compiler/`
> **Source Specification:** `Night_Watch_Rule_Language.pdf` (§1.1–§1.8 and §2 Keyword Table)

## 1. Architecture Overview

The Night Watch rule compiler is a **100% deterministic, zero-LLM** 4-stage pipeline that compiles spoken English rule texts into typed condition ASTs and outcomes in sub-millisecond time:

1. **Literal Protection & Tokenization (`tokenizer.py`)**
   - Protects all double-quoted string literals (`"..."`) as `__STR_i__` placeholders, preserving exact case, whitespace, punctuation (commas, colons), and Bangla/Unicode characters.
   - Provides parenthesis-depth-aware scanning so clarifying parentheticals such as `(transfers, MFS cash-outs, card payments or bill payments)` never fracture top-level boolean clauses.
2. **Outcome & Stop Extraction (`outcome_extractor.py`)**
   - Extracts mandatory `stop` flag (`"don't check any further rules"` → `True`, `"keep checking the rest"` → `False`), supporting both 1-sentence and 2-sentence rules.
   - Splits both **condition-first** (`If <COND>, [then] <OUTCOME>`) and **outcome-first** (`<OUTCOME> when/if <COND>`) structures.
   - Extracts `decision` (`APPROVE`, `HOLD`, `DECLINE`), `reason` (all 5 fraud families + `NONE`), and optional `freeze` (valid only on `DECLINE`). Rejects forbidden outcome words (`stop`, `block`, `reject`, `flag`, `allow`).
3. **Recursive Boolean Condition Parser (`parser.py`)**
   - Parses `all`, `any`, `not`, and nested combinations up to the official maximum depth of **5**.
   - Supports empty condition groups (`"all of an empty list of conditions..."` → `{"all": []}`, `"any of an empty list..."` → `{"any": []}`), `"it is not the case that ..."`, colon-introduced lists (`"all of these:"`, `"any one of these:"`, `"three things come together:"`), `"both ... and ..."`, `"either ... or ..."`, and top-level conjunctions (`", and on top of both of those "`).
   - Guards `"or more"`, `"or less"`, and `"missing or null"` so boundary phrases are never mis-split as boolean `or`.
   - Rejects ambiguous bare `A and B or C` mixes with `RuleCompilationError` (`422 COMPILATION_FAILED`).
4. **Atomic Clause & Keyword Table Semantic Linker (`phrase_mapper.py`)**
   - Maps all 10 operators (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any`, `is_missing`), strict typed values (`int`, `bool`, `null`, quoted `str`, explicit `"the number N"` / `"the string \"...\""` overrides, empty lists, published enums).
   - Links English descriptions to all **36 `event.*` fields**, **8 built-in facts**, and **49 `f.*` historical features**.
   - Maps explicitly undefined concepts (e.g., `"risk score"` or an unsupported window length) to `"unknown.<slug>"` sentinels so runtime evaluation treats them as missing (`Rule Language §1.6 item 5`).
   - Raises `RuleCompilationError` (`422 COMPILATION_FAILED`) on unrecognized/unsupported text rather than guessing.

## 2. Ruleset Compilation & Sorting (`compiler.py`)

- Disabled rules (`enabled: false`) are skipped completely (neither compiled into the active list nor included in `referenced_facts`).
- Enabled rules are sorted by `(priority ASC, id ASC)` using Python Unicode code-point string comparison.
- Each `CompiledRule` precomputes `referenced_facts` (only built-in facts and `f.*` features from `KNOWN_RESPONSE_FACTS`, excluding `event.*` and `unknown.*`).

## 3. Verified Scope & Limitations

- Verified exact AST match on both **Night 0 `R-1` and `R-2`** rulesets against `Rule Language §1.7` (p. 8).
- Because natural English phrasing on hidden nights is free-form within §1.7 conventions, any novel phrasing not yet covered by `phrase_mapper.py` or `parser.py` fails loudly with `RuleCompilationError` (`422`) rather than silently mis-compiling, making gaps immediately observable and easy to extend deterministically.
