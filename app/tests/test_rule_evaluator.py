import unicodedata

import pytest

from app.engine.rule_evaluator import RuleEvaluator

evaluator = RuleEvaluator()


def _eval(cond: dict, *, raw_event: dict | None = None, facts: dict | None = None) -> bool:
    return evaluator.evaluate_condition(
        condition=cond,
        raw_event=raw_event or {},
        computed_facts=facts or {},
    )


def test_strict_json_types_bool_is_not_int() -> None:
    # Official example §1.4: counterparty.is_new == True compared to integer 1 -> False
    assert _eval({"fact": "counterparty.is_new", "op": "eq", "value": 1}, facts={"counterparty.is_new": True}) is False
    assert _eval({"fact": "counterparty.is_new", "op": "eq", "value": 0}, facts={"counterparty.is_new": False}) is False
    assert _eval({"fact": "counterparty.is_new", "op": "eq", "value": True}, facts={"counterparty.is_new": True}) is True

    # neq on mismatched type MUST return False (not True!)
    assert _eval({"fact": "counterparty.is_new", "op": "neq", "value": 1}, facts={"counterparty.is_new": True}) is False
    assert _eval({"fact": "counterparty.is_new", "op": "neq", "value": False}, facts={"counterparty.is_new": True}) is True

    # Numeric comparisons reject booleans and strings
    assert _eval({"fact": "counterparty.is_new", "op": "gte", "value": 1}, facts={"counterparty.is_new": True}) is False
    assert _eval({"fact": "event.amount", "op": "gt", "value": 10}, raw_event={"amount": "100"}) is False
    assert _eval({"fact": "event.amount", "op": "eq", "value": "7000"}, raw_event={"amount": 7000}) is False


def test_all_numeric_operators_including_64bit_integers() -> None:
    big = 10_000_000_000_000  # > 32-bit and > 43-bit
    raw = {"amount": big}
    assert _eval({"fact": "event.amount", "op": "gt", "value": big - 1}, raw_event=raw) is True
    assert _eval({"fact": "event.amount", "op": "gt", "value": big}, raw_event=raw) is False
    assert _eval({"fact": "event.amount", "op": "gte", "value": big}, raw_event=raw) is True
    assert _eval({"fact": "event.amount", "op": "lt", "value": big + 1}, raw_event=raw) is True
    assert _eval({"fact": "event.amount", "op": "lt", "value": big}, raw_event=raw) is False
    assert _eval({"fact": "event.amount", "op": "lte", "value": big}, raw_event=raw) is True
    assert _eval({"fact": "event.amount", "op": "eq", "value": big}, raw_event=raw) is True


def test_in_not_in_and_contains_any_unicode_nfc() -> None:
    # Strict typed in / not_in
    assert _eval({"fact": "counterparty.is_new", "op": "in", "value": [1, "true"]}, facts={"counterparty.is_new": True}) is False
    assert _eval({"fact": "counterparty.is_new", "op": "not_in", "value": [1, "true"]}, facts={"counterparty.is_new": True}) is True
    assert _eval({"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS"]}, raw_event={"rail": "RTGS"}) is True
    assert _eval({"fact": "event.rail", "op": "in", "value": []}, raw_event={"rail": "RTGS"}) is False
    assert _eval({"fact": "event.rail", "op": "not_in", "value": []}, raw_event={"rail": "RTGS"}) is True

    # contains_any: Unicode NFC normalization + lowercasing + Bangla + empty string
    nfd_cafe = unicodedata.normalize("NFD", "Café BONUS")
    nfc_query = unicodedata.normalize("NFC", "café")
    assert _eval({"fact": "event.memo", "op": "contains_any", "value": [nfc_query]}, raw_event={"memo": nfd_cafe}) is True
    assert _eval({"fact": "event.memo", "op": "contains_any", "value": ["জরুরি"]}, raw_event={"memo": "টাকা জরুরি পাঠান"}) is True
    assert _eval({"fact": "event.memo", "op": "contains_any", "value": []}, raw_event={"memo": "anything"}) is False
    assert _eval({"fact": "event.memo", "op": "contains_any", "value": [""]}, raw_event={"memo": ""}) is True
    # Non-string fact -> False
    assert _eval({"fact": "event.amount", "op": "contains_any", "value": ["100"]}, raw_event={"amount": 100}) is False


def test_missing_and_null_facts_and_not_inversion() -> None:
    # Missing or null returns False for every operator except is_missing
    for op, val in [
        ("eq", 1),
        ("neq", 1),
        ("gt", 0),
        ("gte", 0),
        ("lt", 100),
        ("lte", 100),
        ("in", [1, 2]),
        ("not_in", [1, 2]),
        ("contains_any", ["a"]),
    ]:
        assert _eval({"fact": "f.mins_since_sim_swap", "op": op, "value": val}, facts={"f.mins_since_sim_swap": None}) is False
        assert _eval({"fact": "unknown.risk_score", "op": op, "value": val}, facts={}) is False

    # is_missing returns True for missing or null, False for empty string ""
    assert _eval({"fact": "event.memo", "op": "is_missing", "value": None}, raw_event={}) is True
    assert _eval({"fact": "event.memo", "op": "is_missing", "value": None}, raw_event={"memo": None}) is True
    assert _eval({"fact": "event.memo", "op": "is_missing", "value": None}, raw_event={"memo": ""}) is False

    # Surrounding `not` turns False from missing fact into True (§1.4)
    assert _eval({"not": {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}}, facts={"f.mins_since_sim_swap": None}) is True
    assert _eval({"not": {"fact": "event.memo", "op": "neq", "value": "x"}}, raw_event={"memo": None}) is True


def test_empty_all_and_empty_any_and_nested_logic() -> None:
    assert _eval({"all": []}) is True
    assert _eval({"any": []}) is False
    assert _eval({"not": {"any": []}}) is True
    assert _eval(
        {
            "all": [
                {"fact": "event.customer.segment", "op": "eq", "value": "SALARIED"},
                {
                    "any": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"not": {"fact": "event.memo", "op": "is_missing", "value": None}},
                    ]
                },
            ]
        },
        raw_event={"customer": {"segment": "SALARIED"}, "amount": 1000, "memo": "hi"},
    ) is True


def test_ruleset_priority_tie_order_disabled_stop_default_and_determinism() -> None:
    rules = [
        {
            "id": "R-b",
            "priority": 10,
            "enabled": True,
            "when": {"fact": "f.out_count_10m", "op": "gte", "value": 1},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
            "stop": False,
        },
        {
            "id": "R-A",
            "priority": 10,
            "enabled": True,
            "when": {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"},
            "stop": False,
        },
        {
            "id": "R-DISABLED",
            "priority": 1,
            "enabled": False,
            "when": {"fact": "f.failed_logins_45m", "op": "gte", "value": 1},
            "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True},
            "stop": True,
        },
        {
            "id": "R-STOP",
            "priority": 20,
            "enabled": True,
            "when": {"fact": "event.amount", "op": "gte", "value": 10000},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
            "stop": True,
        },
        {
            "id": "R-AFTER-STOP",
            "priority": 30,
            "enabled": True,
            "when": {"all": []},
            "then": {"decision": "HOLD", "reason": "DORMANT_REACTIVATION"},
            "stop": False,
        },
    ]

    raw_event = {"amount": 20000}
    computed_facts = {
        "f.mins_since_sim_swap": 15,
        "f.out_count_10m": 2,
        "f.failed_logins_45m": 5,  # disabled rule -> MUST NOT appear in response facts
    }

    res1 = evaluator.evaluate_ruleset(
        compiled_rules=rules,
        default_decision="APPROVE",
        default_reason="NONE",
        raw_event=raw_event,
        computed_facts=computed_facts,
    )
    res2 = evaluator.evaluate_ruleset(
        compiled_rules=rules,
        default_decision="APPROVE",
        default_reason="NONE",
        raw_event=raw_event,
        computed_facts=computed_facts,
    )
    assert res1 == res2  # 100% deterministic
    # Priority 10 ties broken by code-point ("R-A" < "R-b"), then R-STOP stops before R-AFTER-STOP
    assert res1.matched_rules == ["R-A", "R-b", "R-STOP"]
    assert res1.decision == "DECLINE"
    assert res1.reason_codes == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]
    assert res1.freeze is True
    # Only enabled rules' built-in facts & f.* features (no event.amount, no disabled f.failed_logins_45m)
    assert res1.facts == {"f.mins_since_sim_swap": 15, "f.out_count_10m": 2}

    # Default fallback when no rule matches (and missing facts represented as None)
    res_def = evaluator.evaluate_ruleset(
        compiled_rules=rules[:-1],  # exclude always-true R-AFTER-STOP
        default_decision="APPROVE",
        default_reason="NONE",
        raw_event={"amount": 100},
        computed_facts={},
    )
    assert res_def.decision == "APPROVE"
    assert res_def.reason_codes == ["NONE"]
    assert res_def.matched_rules == []
    assert res_def.freeze is False
    assert res_def.facts == {"f.mins_since_sim_swap": None, "f.out_count_10m": None}
