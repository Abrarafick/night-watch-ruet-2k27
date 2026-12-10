import json
from pathlib import Path

import pytest

from app.engine.rule_compiler import (
    RuleCompilationError,
    compile_rule,
    compile_ruleset,
)
from app.schemas.events import RuleInputConfig, RulesetConfig


def _make_rule(text: str, *, rid: str = "R-1", priority: int = 10, enabled: bool = True) -> RuleInputConfig:
    return RuleInputConfig(id=rid, priority=priority, enabled=enabled, text=text)


def test_night_0_r1_and_r2_match_exact_official_ast() -> None:
    """Compile Night 0 R-1 and R-2 from Night_Watch_Night_0.json and verify exact §1.7 AST."""
    night_0 = json.loads(Path("Night_Watch_Night_0.json").read_text(encoding="utf-8"))
    r1_cfg = RulesetConfig.model_validate(night_0["deliveries"][0]["event"]["config"]["rules"])
    r2_cfg = RulesetConfig.model_validate(night_0["deliveries"][4]["event"]["rules"])

    expected_ato_02_when = {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    }
    expected_ato_02_then = {
        "decision": "DECLINE",
        "reason": "ACCOUNT_TAKEOVER",
        "freeze": True,
    }
    expected_ato_03_when = {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    }
    expected_ato_03_then = {
        "decision": "HOLD",
        "reason": "ACCOUNT_TAKEOVER",
    }

    compiled_r1 = compile_ruleset(r1_cfg)
    assert len(compiled_r1) == 1
    assert compiled_r1[0].id == "R-ATO-02"
    assert compiled_r1[0].when.to_dict() == expected_ato_02_when
    assert compiled_r1[0].then.to_dict() == expected_ato_02_then
    assert compiled_r1[0].stop is True
    assert set(compiled_r1[0].referenced_facts) == {
        "f.mins_since_sim_swap",
        "counterparty.is_new",
        "f.out_count_10m",
    }

    compiled_r2 = compile_ruleset(r2_cfg)
    assert [r.id for r in compiled_r2] == ["R-ATO-02", "R-ATO-03"]
    assert compiled_r2[0].when.to_dict() == expected_ato_02_when
    assert compiled_r2[0].then.to_dict() == expected_ato_02_then
    assert compiled_r2[0].stop is True
    assert compiled_r2[1].when.to_dict() == expected_ato_03_when
    assert compiled_r2[1].then.to_dict() == expected_ato_03_then
    assert compiled_r2[1].stop is False
    assert set(compiled_r2[1].referenced_facts) == {
        "f.failed_logins_45m",
        "f.mins_since_sim_swap",
    }


def test_threshold_boundaries_and_explicit_type_overrides() -> None:
    # gt, lt, gte, lte
    r_gt = compile_rule(
        _make_rule("If the amount is more than 10000 Taka, hold it for the analysts as mule activity, and keep checking the rest.")
    )
    assert r_gt.when.to_dict() == {"fact": "event.amount", "op": "gt", "value": 10000}

    r_lt = compile_rule(
        _make_rule("Approve it with no fraud reason if the amount is less than 500 Taka. Keep checking the rest.")
    )
    assert r_lt.when.to_dict() == {"fact": "event.amount", "op": "lt", "value": 500}
    assert r_lt.then.to_dict() == {"decision": "APPROVE", "reason": "NONE"}
    assert r_lt.stop is False

    r_lte = compile_rule(
        _make_rule("If the available balance is no more than 100 Taka, decline it as card testing, and don't check any further rules.")
    )
    assert r_lte.when.to_dict() == {"fact": "account.balance", "op": "lte", "value": 100}

    # Explicit type mismatch override from §1.4 & §1.7: "the number 1"
    r_type = compile_rule(
        _make_rule("If whether the payee is new equals the number 1, hold it as an account takeover, and keep checking the rest.")
    )
    assert r_type.when.to_dict() == {"fact": "counterparty.is_new", "op": "eq", "value": 1}

    # Explicit string override: "the string \"7000\""
    r_str = compile_rule(
        _make_rule('If the amount is equal to the string "7000", decline it as card testing, and keep checking the rest.')
    )
    assert r_str.when.to_dict() == {"fact": "event.amount", "op": "eq", "value": "7000"}


def test_quoted_bangla_english_strings_contains_any_lists_and_empty_lists() -> None:
    r_bangla = compile_rule(
        _make_rule(
            'If the memo contains any of these, ignoring case: "জরুরি টাকা", "invest, bonus", "Cash", '
            "then hold it for the analysts as a social engineering scam, and keep checking the rest."
        )
    )
    assert r_bangla.when.to_dict() == {
        "fact": "event.memo",
        "op": "contains_any",
        "value": ["জরুরি টাকা", "invest, bonus", "Cash"],
    }
    assert r_bangla.then.reason == "SOCIAL_ENGINEERING_SCAM"

    # Single-element not_in list (§1.7)
    r_not_in = compile_rule(
        _make_rule(
            'If the merchant\'s country is none of these: "BD", hold it for the analysts as card testing, and keep checking the rest.'
        )
    )
    assert r_not_in.when.to_dict() == {
        "fact": "event.merchant.country",
        "op": "not_in",
        "value": ["BD"],
    }

    # Empty list of values
    r_empty_in = compile_rule(
        _make_rule(
            "If the rail is one of an empty list of values, which is never true, decline it as mule activity, and keep checking the rest."
        )
    )
    assert r_empty_in.when.to_dict() == {"fact": "event.rail", "op": "in", "value": []}

    # Empty list of conditions
    r_empty_all = compile_rule(
        _make_rule(
            "If all of an empty list of conditions are met, which is always true, approve it with no fraud reason, and don't check any further rules."
        )
    )
    assert r_empty_all.when.to_dict() == {"all": []}


def test_nested_and_or_not_and_is_missing_and_neq() -> None:
    r = compile_rule(
        _make_rule(
            "If it is not the case that either the memo is missing or null or the rail is not equal to RTGS, "
            "then hold it for the analysts as a dormant reactivation, and keep checking the rest."
        )
    )
    assert r.when.to_dict() == {
        "not": {
            "any": [
                {"fact": "event.memo", "op": "is_missing", "value": None},
                {"fact": "event.rail", "op": "neq", "value": "RTGS"},
            ]
        }
    }
    assert r.then.reason == "DORMANT_REACTIVATION"

    # Colon-introduced "any one of these:" + "all of these:"
    r2 = compile_rule(
        _make_rule(
            "Decline it as mule activity when any one of these: "
            "the customer is aged 60 or more, "
            "the payee is a confirmed fraudster, "
            "both the amount is at least 20000 Taka and sent by INTERNAL. "
            "Once that matches, don't check any further rules."
        )
    )
    assert r2.when.to_dict() == {
        "any": [
            {"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
            {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
            {
                "all": [
                    {"fact": "event.amount", "op": "gte", "value": 20000},
                    {"fact": "event.rail", "op": "eq", "value": "INTERNAL"},
                ]
            },
        ]
    }


def test_priority_code_point_sorting_and_disabled_rules_skipped() -> None:
    rs = RulesetConfig(
        version="R-SORT",
        default={"decision": "APPROVE", "reason": "NONE"},
        rules=[
            _make_rule(
                "If the amount is at least 100 Taka, hold it as mule activity, and keep checking the rest.",
                rid="R-b",
                priority=10,
                enabled=True,
            ),
            _make_rule(
                "If the amount is at least 100 Taka, hold it as mule activity, and keep checking the rest.",
                rid="R-A",
                priority=10,
                enabled=True,
            ),
            _make_rule(
                "Completely unsupported gibberish that should be ignored because disabled",
                rid="R-DISABLED",
                priority=1,
                enabled=False,
            ),
            _make_rule(
                "If the amount is at least 100 Taka, hold it as mule activity, and keep checking the rest.",
                rid="R-0",
                priority=5,
                enabled=True,
            ),
        ],
    )
    compiled = compile_ruleset(rs)
    # Priority 5 first, then priority 10 sorted by ASCII/Unicode code point ("R-A" < "R-b")
    assert [r.id for r in compiled] == ["R-0", "R-A", "R-b"]


def test_unknown_concept_compiles_to_missing_sentinel_while_unsupported_text_raises_422() -> None:
    # Undefined concept ("risk score") -> compiles to unknown.* sentinel (§1.6 item 5)
    r_unk = compile_rule(
        _make_rule(
            "If the customer's risk score is at least 80, hold it for the analysts as mule activity, and keep checking the rest."
        )
    )
    assert r_unk.when.to_dict()["fact"].startswith("unknown.")
    assert r_unk.referenced_facts == ()  # unknown facts are NOT graded in response facts

    # Missing stop clause -> 422 RuleCompilationError
    with pytest.raises(RuleCompilationError):
        compile_rule(_make_rule("If the amount is at least 100 Taka, hold it as mule activity."))

    # Unsupported outcome word ("block") -> 422 RuleCompilationError
    with pytest.raises(RuleCompilationError):
        compile_rule(
            _make_rule("If the amount is at least 100 Taka, block it as mule activity, and keep checking the rest.")
        )

    # Freeze on non-DECLINE -> 422 RuleCompilationError
    with pytest.raises(RuleCompilationError):
        compile_rule(
            _make_rule(
                "If the amount is at least 100 Taka, hold it as mule activity, freeze the account, and keep checking the rest."
            )
        )

    # Unparseable gibberish -> 422 RuleCompilationError
    with pytest.raises(RuleCompilationError):
        compile_rule(_make_rule("Just do something smart with the transaction, and keep checking the rest."))
