from dataclasses import dataclass
from typing import Any
import unicodedata

from app.engine.keyword_table import extract_response_facts_for_rules
from app.engine.outcome_resolver import (
    MatchedRuleOutcome,
    OutcomeResolver,
    ResolvedOutcome,
)


def _json_type(value: Any) -> str:
    """Classify a Python value into its strict JSON type (bool != int)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "dict"
    return "other"


def strict_json_equals(left: Any, right: Any) -> bool:
    """Strict JSON equality where booleans are NEVER equal to integers."""
    return _json_type(left) == _json_type(right) and left == right


def resolve_event_field(raw_event: dict[str, Any], dotted_path: str) -> Any:
    """Resolve an event.<path> dotted field from the raw event JSON object.

    Array elements cannot be addressed (§1.5). Absent or null paths return None.
    Empty string "" is present and returned as "".
    """
    if not dotted_path.startswith("event."):
        return None
    parts = dotted_path.split(".")[1:]
    current: Any = raw_event
    for part in parts:
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


@dataclass(frozen=True)
class EvaluationResult:
    """Complete deterministic output of evaluating a live ruleset against an event."""

    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool
    facts: dict[str, Any]


class RuleEvaluator:
    """Deterministic AST evaluator implementing Night Watch Rule Language §§1.2–1.5."""

    def __init__(self, outcome_resolver: OutcomeResolver | None = None) -> None:
        self._resolver = outcome_resolver or OutcomeResolver()

    def evaluate_ruleset(
        self,
        *,
        compiled_rules: list[dict[str, Any]],
        default_decision: str,
        default_reason: str,
        raw_event: dict[str, Any],
        computed_facts: dict[str, Any],
    ) -> EvaluationResult:
        """Evaluate all enabled rules in (priority asc, id code-point asc) order."""
        enabled_rules = [r for r in compiled_rules if r.get("enabled", False)]
        enabled_rules.sort(key=lambda r: (r["priority"], r["id"]))

        # Response facts: every built-in fact and f.* feature read by enabled rules
        required_fact_names = extract_response_facts_for_rules(enabled_rules)
        response_facts: dict[str, Any] = {
            name: computed_facts.get(name, None) for name in required_fact_names
        }

        matched_outcomes: list[MatchedRuleOutcome] = []
        for rule in enabled_rules:
            if self.evaluate_condition(
                condition=rule["when"],
                raw_event=raw_event,
                computed_facts=computed_facts,
            ):
                then = rule["then"]
                matched_outcomes.append(
                    MatchedRuleOutcome(
                        rule_id=rule["id"],
                        decision=then["decision"],
                        reason=then["reason"],
                        freeze=bool(then.get("freeze", False)),
                    )
                )
                if rule.get("stop", False):
                    break

        resolved: ResolvedOutcome = self._resolver.resolve(
            matched_outcomes,
            default_decision=default_decision,
            default_reason=default_reason,
        )

        return EvaluationResult(
            decision=resolved.decision,
            reason_codes=resolved.reason_codes,
            matched_rules=resolved.matched_rules,
            freeze=resolved.freeze,
            facts=response_facts,
        )

    def evaluate_condition(
        self,
        *,
        condition: dict[str, Any],
        raw_event: dict[str, Any],
        computed_facts: dict[str, Any],
    ) -> bool:
        """Recursively evaluate a condition node to strict True or False."""
        if "all" in condition:
            return all(
                self.evaluate_condition(
                    condition=child,
                    raw_event=raw_event,
                    computed_facts=computed_facts,
                )
                for child in condition["all"]
            )

        if "any" in condition:
            return any(
                self.evaluate_condition(
                    condition=child,
                    raw_event=raw_event,
                    computed_facts=computed_facts,
                )
                for child in condition["any"]
            )

        if "not" in condition:
            return not self.evaluate_condition(
                condition=condition["not"],
                raw_event=raw_event,
                computed_facts=computed_facts,
            )

        if "fact" in condition:
            fact_name: str = condition["fact"]
            op: str = condition["op"]
            target: Any = condition.get("value")
            fact_val = self._lookup_fact(fact_name, raw_event, computed_facts)
            return self._evaluate_leaf(fact_val=fact_val, op=op, target=target)

        return False

    @staticmethod
    def _lookup_fact(
        fact_name: str,
        raw_event: dict[str, Any],
        computed_facts: dict[str, Any],
    ) -> Any:
        if fact_name.startswith("event."):
            return resolve_event_field(raw_event, fact_name)
        return computed_facts.get(fact_name, None)

    @staticmethod
    def _evaluate_leaf(*, fact_val: Any, op: str, target: Any) -> bool:
        if op == "is_missing":
            return fact_val is None

        # Rule Language §1.4: missing or null fact is always False for every other operator
        if fact_val is None:
            return False

        if op == "eq":
            return strict_json_equals(fact_val, target)

        if op == "neq":
            # Must be same JSON type; type mismatch returns False (not True)
            if _json_type(fact_val) != _json_type(target):
                return False
            return fact_val != target

        if op in ("gt", "gte", "lt", "lte"):
            if _json_type(fact_val) != "int" or _json_type(target) != "int":
                return False
            if op == "gt":
                return fact_val > target
            if op == "gte":
                return fact_val >= target
            if op == "lt":
                return fact_val < target
            return fact_val <= target

        if op == "in":
            if not isinstance(target, list):
                return False
            return any(strict_json_equals(fact_val, el) for el in target)

        if op == "not_in":
            if not isinstance(target, list):
                return False
            return all(not strict_json_equals(fact_val, el) for el in target)

        if op == "contains_any":
            if _json_type(fact_val) != "str" or not isinstance(target, list):
                return False
            normalized_fact = unicodedata.normalize("NFC", fact_val).lower()
            for el in target:
                if _json_type(el) == "str":
                    normalized_el = unicodedata.normalize("NFC", el).lower()
                    if normalized_el in normalized_fact:
                        return True
            return False

        return False
