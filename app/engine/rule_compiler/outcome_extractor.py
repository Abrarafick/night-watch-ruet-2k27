from dataclasses import dataclass
import re

from app.engine.rule_compiler.ast_models import DecisionLiteral, ReasonLiteral, RuleOutcome
from app.engine.rule_compiler.errors import RuleCompilationError
from app.engine.rule_compiler.tokenizer import find_top_level

_STOP_TRUE_RE = re.compile(
    r"(?:(?:[.,;]\s*)?(?:once\s+that\s+matches,?\s*|if\s+it\s+matches,?\s*|when\s+it\s+matches,?\s*)?"
    r"(?:,?\s*and\s+)?)?(?:don't|do\s+not)\s+check\s+any\s+further\s+rules\.?\s*$",
    re.IGNORECASE,
)
_STOP_FALSE_RE = re.compile(
    r"(?:(?:[.,;]\s*)?(?:once\s+that\s+matches,?\s*|if\s+it\s+matches,?\s*|when\s+it\s+matches,?\s*)?"
    r"(?:,?\s*and\s+)?)?keep\s+checking\s+the\s+rest\.?\s*$",
    re.IGNORECASE,
)

_REASON_PATTERNS: tuple[tuple[re.Pattern[str], ReasonLiteral], ...] = (
    (re.compile(r"\baccount\s+takeover\b", re.IGNORECASE), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bmule\s+activity\b", re.IGNORECASE), "MULE_ACTIVITY"),
    (re.compile(r"\bsocial\s+engineering\s+scam\b", re.IGNORECASE), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bcard\s+testing\b", re.IGNORECASE), "CARD_TESTING"),
    (re.compile(r"\bdormant\s+reactivation\b", re.IGNORECASE), "DORMANT_REACTIVATION"),
    (re.compile(r"\bno\s+fraud\s+reason\b", re.IGNORECASE), "NONE"),
)

_DECISION_PATTERNS: tuple[tuple[re.Pattern[str], DecisionLiteral], ...] = (
    (re.compile(r"\bdecline\b", re.IGNORECASE), "DECLINE"),
    (re.compile(r"\bhold\b", re.IGNORECASE), "HOLD"),
    (re.compile(r"\bapprove\b", re.IGNORECASE), "APPROVE"),
)

_FREEZE_RE = re.compile(r"\bfreeze\s+the\s+account\b", re.IGNORECASE)

# Outcome clause trigger in condition-first rules
_COND_FIRST_OUTCOME_RE = re.compile(
    r"(?:,\s*then\s+|\s+then\s+|,\s+)(?=(?:approve|hold|decline)\b)",
    re.IGNORECASE,
)

# Condition trigger in outcome-first rules
_OUTCOME_FIRST_COND_RE = re.compile(r"\s+(?:when|if)\s+", re.IGNORECASE)


@dataclass(frozen=True)
class ExtractedRuleParts:
    condition_text: str
    outcome: RuleOutcome
    stop: bool


def extract_outcome_and_condition(protected_text: str) -> ExtractedRuleParts:
    """Split a protected rule text into (condition_text, RuleOutcome, stop)."""
    text = protected_text.strip()
    if not text:
        raise RuleCompilationError("Empty rule text")

    # 1. Extract mandatory stop flag
    stop: bool | None = None
    m_true = _STOP_TRUE_RE.search(text)
    m_false = _STOP_FALSE_RE.search(text)
    if m_true and m_false:
        raise RuleCompilationError("Conflicting stop clauses in rule text")
    if m_true:
        stop = True
        remainder = text[: m_true.start()].strip().rstrip(".,;").strip()
    elif m_false:
        stop = False
        remainder = text[: m_false.start()].strip().rstrip(".,;").strip()
    else:
        raise RuleCompilationError("Missing mandatory stop clause in rule text")

    if not remainder:
        raise RuleCompilationError("Rule text has no condition or outcome")

    # 2. Split into condition_text and outcome_text (condition-first vs outcome-first)
    lower = remainder.lower()
    if lower.startswith(("if ", "when ")):
        # Condition-first: strip leading "If "/"When " and locate outcome clause
        body = re.sub(r"^(?:if|when)\s+", "", remainder, flags=re.IGNORECASE).strip()
        m_out = find_top_level(body, _COND_FIRST_OUTCOME_RE.pattern)
        if m_out is None:
            raise RuleCompilationError("Could not locate outcome clause in condition-first rule")
        condition_text = body[: m_out.start()].strip().rstrip(",").strip()
        outcome_text = body[m_out.end() :].strip()
    elif lower.startswith(("approve ", "hold ", "decline ")):
        # Outcome-first: split at first top-level "when"/"if"
        m_cond = find_top_level(remainder, _OUTCOME_FIRST_COND_RE.pattern)
        if m_cond is None:
            raise RuleCompilationError("Could not locate condition clause in outcome-first rule")
        outcome_text = remainder[: m_cond.start()].strip().rstrip(",").strip()
        condition_text = remainder[m_cond.end() :].strip()
    else:
        raise RuleCompilationError(f"Unsupported rule opening: {remainder[:60]!r}")

    if not condition_text:
        raise RuleCompilationError("Empty condition clause in rule text")

    outcome = _parse_outcome_text(outcome_text)
    return ExtractedRuleParts(condition_text=condition_text, outcome=outcome, stop=stop)


def _parse_outcome_text(outcome_text: str) -> RuleOutcome:
    decision: DecisionLiteral | None = None
    for pat, dec in _DECISION_PATTERNS:
        if pat.search(outcome_text):
            if decision is not None:
                raise RuleCompilationError(f"Multiple decisions found in outcome: {outcome_text!r}")
            decision = dec

    if decision is None:
        raise RuleCompilationError(f"Missing valid decision in outcome: {outcome_text!r}")

    reason: ReasonLiteral | None = None
    for pat, rsn in _REASON_PATTERNS:
        if pat.search(outcome_text):
            if reason is not None:
                raise RuleCompilationError(f"Multiple reasons found in outcome: {outcome_text!r}")
            reason = rsn

    if reason is None:
        raise RuleCompilationError(f"Missing valid fraud reason in outcome: {outcome_text!r}")

    freeze = bool(_FREEZE_RE.search(outcome_text))
    if freeze and decision != "DECLINE":
        raise RuleCompilationError("Freeze action is only valid on DECLINE rules")

    return RuleOutcome(decision=decision, reason=reason, freeze=freeze)
