from dataclasses import dataclass, field
from typing import Any, Literal

OperatorLiteral = Literal[
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
]

DecisionLiteral = Literal["APPROVE", "HOLD", "DECLINE"]
ReasonLiteral = Literal[
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
]


@dataclass(frozen=True)
class LeafCondition:
    fact: str
    op: OperatorLiteral
    value: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {"fact": self.fact, "op": self.op, "value": self.value}


@dataclass(frozen=True)
class AllCondition:
    children: tuple["ConditionNode", ...]

    def to_dict(self) -> dict[str, Any]:
        return {"all": [c.to_dict() for c in self.children]}


@dataclass(frozen=True)
class AnyCondition:
    children: tuple["ConditionNode", ...]

    def to_dict(self) -> dict[str, Any]:
        return {"any": [c.to_dict() for c in self.children]}


@dataclass(frozen=True)
class NotCondition:
    child: "ConditionNode"

    def to_dict(self) -> dict[str, Any]:
        return {"not": self.child.to_dict()}


ConditionNode = LeafCondition | AllCondition | AnyCondition | NotCondition


@dataclass(frozen=True)
class RuleOutcome:
    decision: DecisionLiteral
    reason: ReasonLiteral
    freeze: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "decision": self.decision,
            "reason": self.reason,
        }
        if self.freeze:
            out["freeze"] = True
        return out


@dataclass(frozen=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: ConditionNode
    then: RuleOutcome
    stop: bool
    referenced_facts: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "priority": self.priority,
            "enabled": self.enabled,
            "when": self.when.to_dict(),
            "then": self.then.to_dict(),
            "stop": self.stop,
            "referenced_facts": list(self.referenced_facts),
        }
