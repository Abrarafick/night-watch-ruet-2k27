from dataclasses import dataclass

_DECISION_SEVERITY: dict[str, int] = {
    "APPROVE": 0,
    "HOLD": 1,
    "DECLINE": 2,
}


@dataclass(frozen=True)
class MatchedRuleOutcome:
    """Outcome emitted by a single matching rule in evaluation order."""

    rule_id: str
    decision: str
    reason: str
    freeze: bool


@dataclass(frozen=True)
class ResolvedOutcome:
    """Final combined decision from all matched rules (or ruleset default)."""

    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool


class OutcomeResolver:
    """Isolated component responsible for combining multiple matched rule outcomes.

    See docs/SPECIFICATION_AMBIGUITIES.md §1 for the distinction between
    official ruleset requirements and the severity-precedence assumption used
    when multiple matching rules (with stop=false) emit conflicting decisions.
    """

    def resolve(
        self,
        matched: list[MatchedRuleOutcome],
        *,
        default_decision: str,
        default_reason: str,
    ) -> ResolvedOutcome:
        if not matched:
            return ResolvedOutcome(
                decision=default_decision,
                reason_codes=[default_reason],
                matched_rules=[],
                freeze=False,
            )

        matched_ids = [m.rule_id for m in matched]

        # Most restrictive decision wins: DECLINE > HOLD > APPROVE
        final_decision = max(
            (m.decision for m in matched),
            key=lambda d: _DECISION_SEVERITY.get(d, -1),
        )

        # Preserve evaluation order, deduplicate, drop NONE if any fraud reason exists
        seen: set[str] = set()
        non_none_reasons: list[str] = []
        for m in matched:
            if m.reason != "NONE" and m.reason not in seen:
                seen.add(m.reason)
                non_none_reasons.append(m.reason)

        reason_codes = non_none_reasons if non_none_reasons else ["NONE"]

        # Problem Statement §10.2 Step 6:
        # "The final decision is DECLINE and any matched DECLINE rule has freeze: true"
        freeze = final_decision == "DECLINE" and any(
            m.decision == "DECLINE" and m.freeze for m in matched
        )

        return ResolvedOutcome(
            decision=final_decision,
            reason_codes=reason_codes,
            matched_rules=matched_ids,
            freeze=freeze,
        )
