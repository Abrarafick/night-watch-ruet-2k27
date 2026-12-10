import re
from typing import Any

from app.engine.keyword_table import FEATURE_SPECS
from app.engine.rule_compiler.ast_models import LeafCondition, OperatorLiteral
from app.engine.rule_compiler.errors import RuleCompilationError
from app.engine.rule_compiler.tokenizer import ProtectedText, split_top_level

# Published enum phrase mappings (Rule Language §1.7 & §2)
_EVENT_TYPE_PHRASES: dict[str, str] = {
    "login": "LOGIN",
    "device change": "DEVICE_CHANGE",
    "sim swap": "SIM_SWAP",
    "password reset": "PASSWORD_RESET",
    "beneficiary add": "BENEFICIARY_ADD",
    "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT",
    "mfs cashout": "MFS_CASHOUT",
    "card payment": "CARD_TXN",
    "bill payment": "BILL_PAY",
    "salary credit": "SALARY_CREDIT",
    "incoming remittance": "REMITTANCE_IN",
    "analyst verdict": "ANALYST_VERDICT",
}

_RAIL_PHRASES: dict[str, str] = {
    "npsb": "NPSB",
    "beftn": "BEFTN",
    "rtgs": "RTGS",
    "internal": "INTERNAL",
}

_SEGMENT_PHRASES: dict[str, str] = {
    "student": "STUDENT",
    "students": "STUDENT",
    "salaried": "SALARIED",
    "business": "BUSINESS",
    "elderly": "ELDERLY",
    "expat family": "EXPAT_FAMILY",
    "expat_family": "EXPAT_FAMILY",
    "general": "GENERAL",
}

_AGE_BAND_PHRASES: dict[str, str] = {
    "18-25": "18-25",
    "26-35": "26-35",
    "36-45": "36-45",
    "46-59": "46-59",
    "60+": "60+",
    "60 or more": "60+",
    "aged 60 or more": "60+",
}

_ENTRY_MODE_PHRASES: dict[str, str] = {
    "online": "ONLINE",
    "pos": "POS",
    "point of sale": "POS",
}

_VERDICT_PHRASES: dict[str, str] = {
    "fraud": "FRAUD",
    "legit": "LEGIT",
}

_ALL_ENUM_MAP: dict[str, str] = {
    **_EVENT_TYPE_PHRASES,
    **_RAIL_PHRASES,
    **_SEGMENT_PHRASES,
    **_AGE_BAND_PHRASES,
    **_ENTRY_MODE_PHRASES,
    **_VERDICT_PHRASES,
}


def parse_atomic_clause(clause: str, protected: ProtectedText) -> LeafCondition:
    """Compile one atomic English comparison clause into a LeafCondition."""
    c = clause.strip().rstrip(".,;").strip()
    if not c:
        raise RuleCompilationError("Empty atomic condition clause")

    # 1. Implicit high-clarity boolean & enum idiomatic clauses from §1.7
    idiomatic = _try_idiomatic_clause(c, protected)
    if idiomatic is not None:
        return idiomatic

    # 2. Explicit operator clauses (checked in strict precedence order)
    # 2a. is_missing
    m_miss = re.match(r"^(.+?)\s+is\s+(?:missing\s+or\s+null|null\s+or\s+missing)$", c, re.IGNORECASE)
    if m_miss:
        fact = resolve_fact_phrase(m_miss.group(1), protected)
        return LeafCondition(fact=fact, op="is_missing", value=None)

    # 2b. contains_any
    m_ca = re.match(
        r"^(.+?)\s+contains\s+any\s+of\s+(?:these,?\s*ignoring\s+case\s*:.+|an\s+empty\s+list.*)$",
        c,
        re.IGNORECASE,
    )
    if m_ca:
        fact = resolve_fact_phrase(m_ca.group(1), protected)
        if re.search(r"an\s+empty\s+list", c, re.IGNORECASE):
            return LeafCondition(fact=fact, op="contains_any", value=[])
        after_colon = c.split(":", 1)[1].strip()
        items = _parse_typed_list(after_colon, protected)
        return LeafCondition(fact=fact, op="contains_any", value=items)

    # 2c. in / not_in (including empty lists)
    m_in = re.match(
        r"^(.+?)\s+is\s+(one\s+of|none\s+of)\s+(?:these\s*:?\s*)?(.+)$",
        c,
        re.IGNORECASE,
    )
    if m_in:
        fact = resolve_fact_phrase(m_in.group(1), protected)
        op: OperatorLiteral = "in" if m_in.group(2).lower().startswith("one") else "not_in"
        rhs = m_in.group(3).strip()
        if re.search(r"\ban\s+empty\s+list\b", rhs, re.IGNORECASE):
            return LeafCondition(fact=fact, op=op, value=[])
        items = _parse_typed_list(rhs, protected)
        return LeafCondition(fact=fact, op=op, value=items)

    # 2d. neq ("is not equal to" / "is something other than")
    m_neq = re.match(
        r"^(.+?)\s+(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\s+(.+)$",
        c,
        re.IGNORECASE,
    )
    if m_neq:
        fact = resolve_fact_phrase(m_neq.group(1), protected)
        val = _parse_typed_value(m_neq.group(2), protected, fact_hint=fact)
        return LeafCondition(fact=fact, op="neq", value=val)

    # 2e. Numeric boundary comparisons (gte, lte, gt, lt) — exact §1.7 wording only
    num_cmp = _try_numeric_comparison(c, protected)
    if num_cmp is not None:
        return num_cmp

    # 2f. Explicit eq ("is equal to" / "equals" checked BEFORE bare "is")
    m_eq_explicit = re.match(r"^(.+?)\s+(?:is\s+equal\s+to|equals)\s+(.+)$", c, re.IGNORECASE)
    if m_eq_explicit:
        fact = resolve_fact_phrase(m_eq_explicit.group(1), protected)
        val = _parse_typed_value(m_eq_explicit.group(2), protected, fact_hint=fact)
        return LeafCondition(fact=fact, op="eq", value=val)

    m_eq = re.match(r"^(.+?)\s+is\s+(.+)$", c, re.IGNORECASE)
    if m_eq:
        fact = resolve_fact_phrase(m_eq.group(1), protected)
        val = _parse_typed_value(m_eq.group(2), protected, fact_hint=fact)
        return LeafCondition(fact=fact, op="eq", value=val)

    raise RuleCompilationError(f"Unsupported atomic condition phrasing: {protected.restore_all_in(c)!r}")


def _try_idiomatic_clause(clause: str, protected: ProtectedText) -> LeafCondition | None:
    low = clause.lower()

    # "it's a transfer to a payee they/this customer have/has never paid before"
    if re.search(r"payee\s+(?:they|this\s+customer|the\s+customer)\s+(?:have|has)\s+never\s+paid\s+before", low):
        if re.search(r"\bequals\b|\bis\s+equal\s+to\b|\bis\s+not\s+equal\s+to\b", low):
            return None
        return LeafCondition(fact="counterparty.is_new", op="eq", value=True)

    # "the customer's SIM was swapped <N> minutes ago or less / or more / ..."
    m_sim = re.search(
        r"(?:sim\s+(?:was\s+swapped|swap\s+was))\s+(?:(at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+)?(-?\d+)\s+minutes?\s*(?:ago)?(?:\s+(or\s+more|or\s+less))?",
        low,
    )
    if m_sim:
        op, num = _extract_boundary_op(m_sim.group(1), m_sim.group(2), m_sim.group(3))
        if op is not None:
            return LeafCondition(fact="f.mins_since_sim_swap", op=op, value=num)

    # "the customer has failed to log in <N> or more times in the <W> minutes before..."
    m_fl = re.search(
        r"failed\s+to\s+log\s+in\s+(?:(at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+)?(-?\d+)(?:\s+(or\s+more|or\s+less))?\s+times?\s+in\s+the\s+(\d+)\s+minutes?\s+before",
        low,
    )
    if m_fl:
        op, num = _extract_boundary_op(m_fl.group(1), m_fl.group(2), m_fl.group(3))
        window = int(m_fl.group(4))
        if op is not None:
            fact = _lookup_failed_logins_feature(window, by_device=("device" in low))
            return LeafCondition(fact=fact, op=op, value=num)

    # "the/this account has already sent / already made <N> or more / at least <N> outgoing payment(s) (...) in the <W> minutes before..."
    m_out_cnt = re.search(
        r"(?:account\s+has\s+already\s+sent|account\s+already\s+(?:made|sent))\s+(?:(at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+)?(-?\d+)(?:\s+(or\s+more|or\s+less))?\s+outgoing\s+payments?.*?in\s+the\s+(\d+)\s+minutes?\s+before",
        low,
    )
    if m_out_cnt:
        op, num = _extract_boundary_op(m_out_cnt.group(1), m_out_cnt.group(2), m_out_cnt.group(3))
        window = int(m_out_cnt.group(4))
        if op is not None:
            fact = _lookup_out_count_feature(window)
            return LeafCondition(fact=fact, op=op, value=num)

    # "sent by RTGS / NPSB / BEFTN / INTERNAL"
    m_rail = re.search(r"\b(?:sent\s+by|over|via)\s+(npsb|beftn|rtgs|internal)\b", low)
    if m_rail:
        return LeafCondition(fact="event.rail", op="eq", value=m_rail.group(1).upper())

    # "elderly customer(s)" / "student customer(s)" etc.
    m_seg = re.search(
        r"\b(student|salaried|business|elderly|expat\s+family|general)\s+customers?\b",
        low,
    )
    if m_seg:
        return LeafCondition(
            fact="event.customer.segment",
            op="eq",
            value=_SEGMENT_PHRASES[m_seg.group(1)],
        )

    # "customer is aged 60 or more" -> age_band == "60+"
    if re.search(r"\baged\s+60\s+or\s+more\b", low):
        return LeafCondition(fact="event.customer.age_band", op="eq", value="60+")

    # "payee is a confirmed fraudster"
    if re.search(r"\bpayee\s+is\s+(?:a\s+)?confirmed\s+fraud(?:ster)?\b", low):
        return LeafCondition(fact="counterparty.confirmed_fraud", op="eq", value=True)

    # "made in the customer's home city" / "at home"
    if re.search(r"\b(?:made\s+in|from)\s+the\s+customer's\s+(?:usual\s+city|home\s+city|home\s+geo)\b", low):
        return LeafCondition(fact="txn.geo_is_home", op="eq", value=True)

    # "card was used online / at a point of sale"
    if re.search(r"\bused\s+online\b", low):
        return LeafCondition(fact="event.entry_mode", op="eq", value="ONLINE")
    if re.search(r"\bused\s+at\s+a\s+point\s+of\s+sale\b", low):
        return LeafCondition(fact="event.entry_mode", op="eq", value="POS")

    # "it is / it's / this event is / the event is a <event_type>"
    m_ev_type = re.fullmatch(
        r"(?:it(?:'s|\s+is)|this\s+event\s+is|the\s+event\s+is)\s+(?:a|an)\s+(.+)",
        low,
    )
    if m_ev_type:
        ev_phrase = m_ev_type.group(1).strip()
        if ev_phrase in _EVENT_TYPE_PHRASES:
            return LeafCondition(fact="event.type", op="eq", value=_EVENT_TYPE_PHRASES[ev_phrase])

    return None


def _extract_boundary_op(
    prefix: str | None, digits: str, suffix: str | None
) -> tuple[OperatorLiteral | None, int]:
    num = int(digits)
    if prefix:
        p = prefix.lower()
        if p == "at least":
            return "gte", num
        if p == "no more than":
            return "lte", num
        if p == "more than":
            return "gt", num
        if p == "less than":
            return "lt", num
    if suffix:
        s = suffix.lower()
        if s == "or more":
            return "gte", num
        if s == "or less":
            return "lte", num
    return None, num


def _try_numeric_comparison(clause: str, protected: ProtectedText) -> LeafCondition | None:
    # Pattern A: "<FACT> is at least / no more than / more than / less than <N> [Taka|minutes|days|%]"
    m_pre = re.match(
        r"^(.+?)\s+(?:is|was|equals)?\s*(at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+(-?\d+)(?:\s+(?:taka|minutes?|days?|times?|percent|%))?$",
        clause,
        re.IGNORECASE,
    )
    if m_pre:
        op, num = _extract_boundary_op(m_pre.group(2), m_pre.group(3), None)
        if op is not None:
            fact = resolve_fact_phrase(m_pre.group(1), protected)
            return LeafCondition(fact=fact, op=op, value=num)

    # Pattern B: "<FACT> is <N> [Taka|minutes|days|times] or more / or less"
    m_suf = re.match(
        r"^(.+?)\s+(?:is|was)\s+(-?\d+)(?:\s+(?:taka|minutes?|days?|times?|percent|%))?\s+(or\s+more|or\s+less)$",
        clause,
        re.IGNORECASE,
    )
    if m_suf:
        op, num = _extract_boundary_op(None, m_suf.group(2), m_suf.group(3))
        if op is not None:
            fact = resolve_fact_phrase(m_suf.group(1), protected)
            return LeafCondition(fact=fact, op=op, value=num)

    return None


def _parse_typed_value(
    raw_rhs: str, protected: ProtectedText, *, fact_hint: str | None = None
) -> Any:
    rhs = raw_rhs.strip().rstrip(".,;").strip()

    # Explicit type overrides (§1.7): "the number 1", "the string __STR_0__"
    m_num = re.fullmatch(r"the\s+number\s+(-?\d+)", rhs, re.IGNORECASE)
    if m_num:
        return int(m_num.group(1))

    m_str = re.fullmatch(r"the\s+string\s+(__STR_\d+__)", rhs, re.IGNORECASE)
    if m_str:
        return protected.restore(m_str.group(1))

    # Protected quoted string
    if re.fullmatch(r"__STR_\d+__", rhs):
        return protected.restore(rhs)

    low = rhs.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None

    # Exact integer (with optional unit "Taka" / "minutes" / "days")
    m_int = re.fullmatch(r"(-?\d+)(?:\s+(?:taka|minutes?|days?|times?))?", low)
    if m_int:
        return int(m_int.group(1))

    # Published enum phrases
    cleaned_enum = re.sub(r"^(?:a|an|the)\s+", "", low).strip()
    if cleaned_enum in _ALL_ENUM_MAP:
        return _ALL_ENUM_MAP[cleaned_enum]

    # Direct uppercase enum token if spoken verbatim
    if rhs in {
        "NPSB", "BEFTN", "RTGS", "INTERNAL",
        "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL",
        "18-25", "26-35", "36-45", "46-59", "60+",
        "ONLINE", "POS", "FRAUD", "LEGIT",
    }:
        return rhs

    raise RuleCompilationError(
        f"Cannot parse typed value {protected.restore_all_in(rhs)!r} (fact={fact_hint})"
    )


def _parse_typed_list(raw_list: str, protected: ProtectedText) -> list[Any]:
    # Strip trailing explanatory notes like ", which is never true"
    cleaned = re.sub(r",?\s*which\s+is\s+(?:never|always)\s+true$", "", raw_list, flags=re.IGNORECASE).strip()
    if not cleaned:
        return []
    parts = split_top_level(cleaned, r"\s*,\s*|\s+or\s+|\s+and\s+")
    return [_parse_typed_value(p, protected) for p in parts if p]


def _lookup_failed_logins_feature(window: int, *, by_device: bool) -> str:
    if by_device:
        return "f.dev_fail_30m" if window == 30 else f"unknown.dev_fail_{window}m"
    if window == 25:
        return "f.failed_25m"
    if window in (20, 30, 45, 60):
        return f"f.failed_logins_{window}m"
    return f"unknown.failed_logins_{window}m"


def _lookup_out_count_feature(window: int) -> str:
    if window == 60:
        return "f.out_cnt_60m"
    if window in (10, 15, 20, 25, 30):
        return f"f.out_count_{window}m"
    return f"unknown.out_count_{window}m"


def _lookup_out_sum_feature(window: int, *, includes_current: bool) -> str:
    if includes_current:
        return "f.out_sum_30m_inc" if window == 30 else f"unknown.out_sum_{window}m_inc"
    if window in (15, 30, 60, 90):
        return f"f.out_sum_{window}m"
    return f"unknown.out_sum_{window}m"


def _extract_window_minutes(low: str) -> int | None:
    m = re.search(r"(\d+)\s+minutes?", low)
    return int(m.group(1)) if m else None


def resolve_fact_phrase(phrase: str, protected: ProtectedText) -> str:
    """Resolve an English fact/feature description to its exact Keyword Table name.

    If the phrase describes a concept explicitly outside the Keyword Table (e.g.,
    an undefined window or a 'risk score'), returns an 'unknown.<slug>' sentinel
    so runtime evaluation treats it as missing per Rule Language §1.6 item 5.
    """
    low = re.sub(r"\s+", " ", phrase.strip().lower())
    window = _extract_window_minutes(low)
    includes_current = bool(
        re.search(r"including\s+(?:this|the\s+current)\s+(?:event|one|payment|transfer)", low)
        or "current event also counts" in low
    )

    # ------------------------------------------------------------------
    # 1. Historical features (f.*) — check before generic event fields!
    # ------------------------------------------------------------------
    # Minutes-since features
    if "minutes" in low and ("since" in low or "ago" in low or "passed" in low):
        if "beneficiary" in low:
            return "counterparty.mins_since_beneficiary_add"
        if "sim swap" in low or "sim was swapped" in low:
            return "f.mins_since_sim_swap"
        if "device change" in low:
            return "f.mins_since_device_change"
        if "password reset" in low or "reset" in low:
            return "f.mins_since_reset"
        if "failed" in low and "login" in low:
            return "f.mins_since_fail"
        if ("successful" in low or "worked" in low) and "login" in low:
            return "f.mins_since_login"
        if "outgoing payment" in low or ("transfer" in low and "bill payment" in low):
            return "f.mins_since_out"

    # Latest-value features
    if "latest" in low or "last" in low:
        if "reset" in low and "method" in low:
            return "f.last_reset_method"
        if "new device" in low and "device change" in low:
            return "f.new_device"
        if "memo" in low:
            if "mfs" in low or "cash-out" in low or "outgoing" in low:
                return "f.last_out_memo"
            if "transfer" in low:
                return "f.last_memo"

    # Windowed historical features
    if window is not None:
        # Distinct aggregations
        if "different" in low or "distinct" in low or "unique" in low:
            if "agent" in low and ("mfs" in low or "cash-out" in low):
                return "f.agents_90m" if window == 90 else f"unknown.agents_{window}m"
            if "customer" in low and "device" in low:
                return "f.dev_people_60m" if window == 60 else f"unknown.dev_people_{window}m"
            if "device" in low and "login" in low:
                return "f.devices_60m" if window == 60 else f"unknown.devices_{window}m"
            if ("sender" in low or "account" in low or "payer" in low) and ("payee" in low or "counterparty" in low):
                if window == 15:
                    return "f.senders_15m"
                if window == 30:
                    return "f.cp_senders_30m"
                if window == 60:
                    return "f.senders_to_cp_60m" if includes_current else "f.payers_60m"
                return f"unknown.cp_senders_{window}m"

        # Max aggregations
        if "largest" in low or "maximum" in low or "max" in low:
            if "card" in low:
                if window == 120:
                    return "f.card_max_120m"
                if window == 30:
                    return "f.card_max_30m"
                return f"unknown.card_max_{window}m"
            if "mfs" in low or "cash-out" in low:
                return "f.cash_max_45m" if window == 45 else f"unknown.cash_max_{window}m"
            if "transfer" in low:
                return "f.tr_max_60m" if window == 60 else f"unknown.tr_max_{window}m"

        # Sum aggregations
        if "sum" in low or "total" in low:
            if "new" in low and "payee" in low and "transfer" in low:
                return "f.out_new_sum_90m" if window == 90 else f"unknown.out_new_sum_{window}m"
            if "transfer" in low and "login" in low:
                return "f.cust_amt_60m" if window == 60 else f"unknown.cust_amt_{window}m"
            if "outgoing payment" in low or ("transfer" in low and "bill payment" in low):
                return _lookup_out_sum_feature(window, includes_current=includes_current)

        # Count aggregations
        if "number of" in low or "count" in low or "earlier" in low or "times" in low:
            if "bill payment" in low and "transfer" not in low:
                return "f.bills_20m" if window == 20 else f"unknown.bills_{window}m"
            if "card payment" in low and "transfer" not in low:
                if "100" in low and ("at most" in low or "or less" in low or "small" in low):
                    return "f.small_card_10m" if window == 10 else f"unknown.small_card_{window}m"
                card_win_map = {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}
                return card_win_map.get(window, f"unknown.card_count_{window}m")
            if ("mfs" in low or "cash-out" in low) and "transfer" not in low:
                if "customer" in low:
                    return "f.cash_count_60m" if window == 60 else f"unknown.cash_count_{window}m"
                return "f.cashouts_10m" if window == 10 else f"unknown.cashouts_{window}m"
            if ("transfer" in low and ("mfs" in low or "cash-out" in low)) and "10000" in low and "device" in low:
                return "f.dev_big_60m" if window == 60 else f"unknown.dev_big_{window}m"
            if "failed" in low and "login" in low:
                return _lookup_failed_logins_feature(window, by_device=("same device" in low))
            if "outgoing payment" in low or ("transfer" in low and "bill payment" in low):
                return _lookup_out_count_feature(window)

    # ------------------------------------------------------------------
    # 2. Built-in facts (8)
    # ------------------------------------------------------------------
    if "available balance" in low or "could still spend" in low or "account balance" in low:
        return "account.balance"
    if "hour" in low and ("dhaka" in low or "clock" in low or "event happened" in low):
        return "txn.hour"
    if ("home" in low and ("city" in low or "district" in low or "geo" in low)) and (
        "whether" in low or "is in" in low or "matches" in low or "same as" in low
    ):
        return "txn.geo_is_home"
    if "percentage" in low or "percent of" in low or "monthly outgoing" in low and "amount" in low:
        return "txn.amount_pct_of_monthly_avg"
    if ("payee" in low or "counterparty" in low) and ("is new" in low or "never paid before" in low):
        return "counterparty.is_new"
    if ("days ago" in low or "days since" in low) and ("first paid" in low or "payee" in low):
        return "counterparty.first_seen_days"
    if ("confirmed" in low and "fraud" in low) and ("payee" in low or "counterparty" in low):
        return "counterparty.confirmed_fraud"

    # ------------------------------------------------------------------
    # 3. Event fields (all 36 event.*)
    # ------------------------------------------------------------------
    if low in ("the event type", "event type", "kind of event"):
        return "event.type"
    if low in ("the amount", "amount", "the payment amount", "the transfer amount", "the transaction amount"):
        return "event.amount"
    if "customer's own account" in low or low in ("the account", "account", "the source account"):
        return "event.account_id"
    if "segment" in low:
        return "event.customer.segment"
    if "age band" in low or "age group" in low:
        return "event.customer.age_band"
    if "account was opened" in low or "account age" in low:
        return "event.customer.account_age_days"
    if "last active" in low:
        return "event.customer.last_active_days"
    if "average monthly outgoing" in low:
        return "event.customer.avg_monthly_out"
    if "usual city" in low or "home city" in low or "home district" in low:
        return "event.customer.home_geo"
    if low in ("the customer", "customer"):
        return "event.customer.id"
    if "rail" in low:
        return "event.rail"
    if "memo" in low:
        return "event.memo"
    if "merchant" in low and "category" in low:
        return "event.merchant.category"
    if "merchant" in low and "country" in low:
        return "event.merchant.country"
    if low in ("the merchant", "merchant"):
        return "event.merchant.id"
    if "how the card was used" in low or "entry mode" in low:
        return "event.entry_mode"
    if "card used" in low or low in ("the card", "card"):
        return "event.card_id"
    if "mfs agent" in low or low in ("the agent", "agent"):
        return "event.agent_id"
    if "biller" in low or "kind of bill" in low:
        return "event.biller_category"
    if "who paid the salary" in low or "salary source" in low:
        return "event.source"
    if "remittance came from" in low or "source country" in low:
        return "event.source_country"
    if "whether the login worked" in low or "login succeeded" in low:
        return "event.success"
    if "device before the change" in low or "old device" in low:
        return "event.old_device_id"
    if "device after the change" in low or "new device" in low:
        return "event.new_device_id"
    if "device used" in low or low in ("the device", "device"):
        return "event.device_id"
    if "how the password was reset" in low or "reset method" in low:
        return "event.method"
    if "saved payee's bank" in low or "beneficiary's bank" in low:
        return "event.beneficiary.bank"
    if "saved payee's name" in low or "beneficiary's name" in low:
        return "event.beneficiary.name"
    if "account saved as a payee" in low or "beneficiary account" in low:
        return "event.beneficiary.account_id"
    if "payee's bank" in low:
        return "event.counterparty.bank"
    if "payee's name" in low:
        return "event.counterparty.name"
    if "date this customer first paid this payee" in low or "first paid date" in low:
        return "event.counterparty.first_seen"
    if "payee's account" in low or "payee account" in low:
        return "event.counterparty.account_id"
    if "where this event was made" in low or "city or district where" in low or low in ("location", "the city"):
        return "event.geo"
    if "earlier event the verdict is about" in low:
        return "event.ref_seq"
    if "analyst verdict" in low or low in ("the verdict", "verdict"):
        return "event.verdict"

    # ------------------------------------------------------------------
    # 4. Known-undefined concept (e.g. "risk score") -> missing sentinel (§1.6 item 5)
    # ------------------------------------------------------------------
    if "risk score" in low or "credit score" in low or "fraud score" in low:
        slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_")
        return f"unknown.{slug}"

    # Verify if a feature name wasn't accidentally matched
    if low in FEATURE_SPECS:
        return low

    raise RuleCompilationError(f"Unrecognized fact phrase: {protected.restore_all_in(phrase)!r}")
