from dataclasses import dataclass
from typing import Any, Literal

AggregationKind = Literal["count", "sum", "max", "distinct", "latest", "mins_since"]
GroupingKey = Literal[
    "account_id",
    "customer.id",
    "card_id",
    "device_id",
    "counterparty.account_id",
]
FilterKind = Literal[
    "none",
    "amount_gte_10000",
    "amount_lte_100",
    "login_failed",
    "login_succeeded",
    "counterparty_is_new",
]

OUTGOING_PAYMENT_TYPES: frozenset[str] = frozenset(
    {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
)

BUILTIN_FACTS: frozenset[str] = frozenset(
    {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
)


@dataclass(frozen=True)
class FeatureSpec:
    """Declarative specification for one official historical feature (Rule Language §2)."""

    name: str
    agg: AggregationKind
    event_types: frozenset[str]
    key: GroupingKey
    window_minutes: int | None
    includes_current: bool
    empty_default: Any
    value_field: str | None = None
    filter_kind: FilterKind = "none"


def _build_feature_specs() -> dict[str, FeatureSpec]:
    specs: list[FeatureSpec] = [
        FeatureSpec(
            name="f.agents_90m",
            agg="distinct",
            event_types=frozenset({"MFS_CASHOUT"}),
            key="account_id",
            window_minutes=90,
            includes_current=True,
            empty_default=0,
            value_field="agent_id",
        ),
        FeatureSpec(
            name="f.bills_20m",
            agg="count",
            event_types=frozenset({"BILL_PAY"}),
            key="account_id",
            window_minutes=20,
            includes_current=False,
            empty_default=0,
        ),
        FeatureSpec(
            name="f.card_30m",
            agg="count",
            event_types=frozenset({"CARD_TXN"}),
            key="card_id",
            window_minutes=30,
            includes_current=False,
            empty_default=0,
        ),
        FeatureSpec(
            name="f.card_cnt_5m",
            agg="count",
            event_types=frozenset({"CARD_TXN"}),
            key="card_id",
            window_minutes=5,
            includes_current=False,
            empty_default=0,
        ),
        FeatureSpec(
            name="f.card_count_10m",
            agg="count",
            event_types=frozenset({"CARD_TXN"}),
            key="card_id",
            window_minutes=10,
            includes_current=False,
            empty_default=0,
        ),
        FeatureSpec(
            name="f.card_max_120m",
            agg="max",
            event_types=frozenset({"CARD_TXN"}),
            key="card_id",
            window_minutes=120,
            includes_current=True,
            empty_default=None,
            value_field="amount",
        ),
        FeatureSpec(
            name="f.card_max_30m",
            agg="max",
            event_types=frozenset({"CARD_TXN"}),
            key="card_id",
            window_minutes=30,
            includes_current=False,
            empty_default=None,
            value_field="amount",
        ),
        FeatureSpec(
            name="f.card_txn_15m",
            agg="count",
            event_types=frozenset({"CARD_TXN"}),
            key="card_id",
            window_minutes=15,
            includes_current=False,
            empty_default=0,
        ),
        FeatureSpec(
            name="f.cash_count_60m",
            agg="count",
            event_types=frozenset({"MFS_CASHOUT"}),
            key="customer.id",
            window_minutes=60,
            includes_current=False,
            empty_default=0,
        ),
        FeatureSpec(
            name="f.cash_max_45m",
            agg="max",
            event_types=frozenset({"MFS_CASHOUT"}),
            key="account_id",
            window_minutes=45,
            includes_current=False,
            empty_default=None,
            value_field="amount",
        ),
        FeatureSpec(
            name="f.cashouts_10m",
            agg="count",
            event_types=frozenset({"MFS_CASHOUT"}),
            key="account_id",
            window_minutes=10,
            includes_current=False,
            empty_default=0,
        ),
        FeatureSpec(
            name="f.cp_senders_30m",
            agg="distinct",
            event_types=frozenset({"TRANSFER"}),
            key="counterparty.account_id",
            window_minutes=30,
            includes_current=True,
            empty_default=0,
            value_field="account_id",
        ),
        FeatureSpec(
            name="f.cust_amt_60m",
            agg="sum",
            event_types=frozenset({"TRANSFER", "LOGIN"}),
            key="customer.id",
            window_minutes=60,
            includes_current=False,
            empty_default=0,
            value_field="amount",
        ),
        FeatureSpec(
            name="f.dev_big_60m",
            agg="count",
            event_types=frozenset({"TRANSFER", "MFS_CASHOUT"}),
            key="device_id",
            window_minutes=60,
            includes_current=False,
            empty_default=0,
            filter_kind="amount_gte_10000",
        ),
        FeatureSpec(
            name="f.dev_fail_30m",
            agg="count",
            event_types=frozenset({"LOGIN"}),
            key="device_id",
            window_minutes=30,
            includes_current=False,
            empty_default=0,
            filter_kind="login_failed",
        ),
        FeatureSpec(
            name="f.dev_people_60m",
            agg="distinct",
            event_types=frozenset({"LOGIN", "TRANSFER"}),
            key="device_id",
            window_minutes=60,
            includes_current=False,
            empty_default=0,
            value_field="customer.id",
        ),
        FeatureSpec(
            name="f.devices_60m",
            agg="distinct",
            event_types=frozenset({"LOGIN"}),
            key="customer.id",
            window_minutes=60,
            includes_current=False,
            empty_default=0,
            value_field="device_id",
        ),
        FeatureSpec(
            name="f.failed_25m",
            agg="count",
            event_types=frozenset({"LOGIN"}),
            key="customer.id",
            window_minutes=25,
            includes_current=False,
            empty_default=0,
            filter_kind="login_failed",
        ),
        *[
            FeatureSpec(
                name=f"f.failed_logins_{n}m",
                agg="count",
                event_types=frozenset({"LOGIN"}),
                key="customer.id",
                window_minutes=n,
                includes_current=False,
                empty_default=0,
                filter_kind="login_failed",
            )
            for n in (20, 30, 45, 60)
        ],
        FeatureSpec(
            name="f.last_memo",
            agg="latest",
            event_types=frozenset({"TRANSFER"}),
            key="account_id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
            value_field="memo",
        ),
        FeatureSpec(
            name="f.last_out_memo",
            agg="latest",
            event_types=frozenset({"TRANSFER", "MFS_CASHOUT"}),
            key="account_id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
            value_field="memo",
        ),
        FeatureSpec(
            name="f.last_reset_method",
            agg="latest",
            event_types=frozenset({"PASSWORD_RESET"}),
            key="customer.id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
            value_field="method",
        ),
        FeatureSpec(
            name="f.mins_since_device_change",
            agg="mins_since",
            event_types=frozenset({"DEVICE_CHANGE"}),
            key="customer.id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
        ),
        FeatureSpec(
            name="f.mins_since_fail",
            agg="mins_since",
            event_types=frozenset({"LOGIN"}),
            key="customer.id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
            filter_kind="login_failed",
        ),
        FeatureSpec(
            name="f.mins_since_login",
            agg="mins_since",
            event_types=frozenset({"LOGIN"}),
            key="customer.id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
            filter_kind="login_succeeded",
        ),
        FeatureSpec(
            name="f.mins_since_out",
            agg="mins_since",
            event_types=OUTGOING_PAYMENT_TYPES,
            key="account_id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
        ),
        FeatureSpec(
            name="f.mins_since_reset",
            agg="mins_since",
            event_types=frozenset({"PASSWORD_RESET"}),
            key="customer.id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
        ),
        FeatureSpec(
            name="f.mins_since_sim_swap",
            agg="mins_since",
            event_types=frozenset({"SIM_SWAP"}),
            key="customer.id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
        ),
        FeatureSpec(
            name="f.new_device",
            agg="latest",
            event_types=frozenset({"DEVICE_CHANGE"}),
            key="customer.id",
            window_minutes=None,
            includes_current=False,
            empty_default=None,
            value_field="new_device_id",
        ),
        FeatureSpec(
            name="f.out_cnt_60m",
            agg="count",
            event_types=OUTGOING_PAYMENT_TYPES,
            key="account_id",
            window_minutes=60,
            includes_current=False,
            empty_default=0,
        ),
        *[
            FeatureSpec(
                name=f"f.out_count_{n}m",
                agg="count",
                event_types=OUTGOING_PAYMENT_TYPES,
                key="account_id",
                window_minutes=n,
                includes_current=False,
                empty_default=0,
            )
            for n in (10, 15, 20, 25, 30)
        ],
        FeatureSpec(
            name="f.out_new_sum_90m",
            agg="sum",
            event_types=frozenset({"TRANSFER"}),
            key="account_id",
            window_minutes=90,
            includes_current=False,
            empty_default=0,
            value_field="amount",
            filter_kind="counterparty_is_new",
        ),
        FeatureSpec(
            name="f.out_sum_30m_inc",
            agg="sum",
            event_types=OUTGOING_PAYMENT_TYPES,
            key="account_id",
            window_minutes=30,
            includes_current=True,
            empty_default=0,
            value_field="amount",
        ),
        *[
            FeatureSpec(
                name=f"f.out_sum_{n}m",
                agg="sum",
                event_types=OUTGOING_PAYMENT_TYPES,
                key="account_id",
                window_minutes=n,
                includes_current=False,
                empty_default=0,
                value_field="amount",
            )
            for n in (15, 30, 60, 90)
        ],
        FeatureSpec(
            name="f.payers_60m",
            agg="distinct",
            event_types=frozenset({"TRANSFER"}),
            key="counterparty.account_id",
            window_minutes=60,
            includes_current=False,
            empty_default=0,
            value_field="account_id",
        ),
        FeatureSpec(
            name="f.senders_15m",
            agg="distinct",
            event_types=frozenset({"TRANSFER"}),
            key="counterparty.account_id",
            window_minutes=15,
            includes_current=True,
            empty_default=0,
            value_field="account_id",
        ),
        FeatureSpec(
            name="f.senders_to_cp_60m",
            agg="distinct",
            event_types=frozenset({"TRANSFER"}),
            key="counterparty.account_id",
            window_minutes=60,
            includes_current=True,
            empty_default=0,
            value_field="account_id",
        ),
        FeatureSpec(
            name="f.small_card_10m",
            agg="count",
            event_types=frozenset({"CARD_TXN"}),
            key="card_id",
            window_minutes=10,
            includes_current=False,
            empty_default=0,
            filter_kind="amount_lte_100",
        ),
        FeatureSpec(
            name="f.tr_max_60m",
            agg="max",
            event_types=frozenset({"TRANSFER"}),
            key="account_id",
            window_minutes=60,
            includes_current=False,
            empty_default=None,
            value_field="amount",
        ),
    ]
    return {spec.name: spec for spec in specs}


FEATURE_SPECS: dict[str, FeatureSpec] = _build_feature_specs()
KNOWN_RESPONSE_FACTS: frozenset[str] = BUILTIN_FACTS | frozenset(FEATURE_SPECS.keys())


def extract_facts_from_condition(condition: dict[str, Any]) -> list[str]:
    """Collect all built-in facts and f.* features referenced in a condition AST.

    Excludes event.* fields and unknown names not in the official Keyword Table.
    Preserves first-seen order without duplicates.
    """
    seen: set[str] = set()
    ordered: list[str] = []

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "fact" in node:
            fact_name = node["fact"]
            if (
                isinstance(fact_name, str)
                and fact_name in KNOWN_RESPONSE_FACTS
                and fact_name not in seen
            ):
                seen.add(fact_name)
                ordered.append(fact_name)
            return
        if "all" in node and isinstance(node["all"], list):
            for child in node["all"]:
                _walk(child)
        elif "any" in node and isinstance(node["any"], list):
            for child in node["any"]:
                _walk(child)
        elif "not" in node:
            _walk(node["not"])

    _walk(condition)
    return ordered


def extract_response_facts_for_rules(compiled_rules: list[dict[str, Any]]) -> list[str]:
    """Return ordered unique built-in facts & f.* features read by ENABLED rules only."""
    seen: set[str] = set()
    ordered: list[str] = []
    for rule in compiled_rules:
        if not rule.get("enabled", False):
            continue
        when = rule.get("when")
        if isinstance(when, dict):
            for fact_name in extract_facts_from_condition(when):
                if fact_name not in seen:
                    seen.add(fact_name)
                    ordered.append(fact_name)
    return ordered
