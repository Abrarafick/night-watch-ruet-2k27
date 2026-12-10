from typing import Any

from app.engine.keyword_table import extract_facts_from_condition
from app.engine.rule_compiler.ast_models import CompiledRule
from app.engine.rule_compiler.outcome_extractor import extract_outcome_and_condition
from app.engine.rule_compiler.parser import parse_condition
from app.engine.rule_compiler.tokenizer import protect_quoted_literals
from app.schemas.events import RuleInputConfig, RulesetConfig


def compile_rule(rule: RuleInputConfig) -> CompiledRule:
    """Deterministically compile a single English rule into a CompiledRule AST."""
    protected = protect_quoted_literals(rule.text)
    extracted = extract_outcome_and_condition(protected.text)
    condition_ast = parse_condition(extracted.condition_text, protected, depth=0)
    referenced = tuple(extract_facts_from_condition(condition_ast.to_dict()))
    return CompiledRule(
        id=rule.id,
        priority=rule.priority,
        enabled=rule.enabled,
        when=condition_ast,
        then=extracted.outcome,
        stop=extracted.stop,
        referenced_facts=referenced,
    )


def compile_ruleset(ruleset: RulesetConfig) -> list[CompiledRule]:
    """Compile all enabled rules in a ruleset and sort by (priority asc, id code-point asc).

    Disabled rules are skipped completely and never evaluated or included in response facts.
    """
    compiled: list[CompiledRule] = []
    for rule in ruleset.rules:
        if not rule.enabled:
            continue
        compiled.append(compile_rule(rule))

    compiled.sort(key=lambda r: (r.priority, r.id))
    return compiled


def compile_ruleset_to_dicts(ruleset: RulesetConfig) -> list[dict[str, Any]]:
    """Serialize compiled enabled rules into JSONB-ready dicts for persistence."""
    return [r.to_dict() for r in compile_ruleset(ruleset)]
