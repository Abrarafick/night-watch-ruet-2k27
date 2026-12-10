from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal, Union

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from app.core.time_utils import parse_bst_timestamp, parse_iso_date


def _validate_bst_timestamp(value: str) -> str:
    parse_bst_timestamp(value)
    return value


def _validate_iso_date(value: str) -> str:
    parse_iso_date(value)
    return value


NonEmptyStrictStr = Annotated[StrictStr, Field(min_length=1)]
PositiveStrictInt = Annotated[StrictInt, Field(gt=0)]
NonNegativeStrictInt = Annotated[StrictInt, Field(ge=0)]
BstTimestampStr = Annotated[StrictStr, AfterValidator(_validate_bst_timestamp)]
IsoDateStr = Annotated[StrictStr, AfterValidator(_validate_iso_date)]


class EventType(StrEnum):
    """All 15 official Night Watch event types (Problem Statement §7.3)."""

    ANALYST_VERDICT = "ANALYST_VERDICT"
    BENEFICIARY_ADD = "BENEFICIARY_ADD"
    BILL_PAY = "BILL_PAY"
    CARD_TXN = "CARD_TXN"
    DEVICE_CHANGE = "DEVICE_CHANGE"
    LOGIN = "LOGIN"
    MFS_CASHOUT = "MFS_CASHOUT"
    PASSWORD_RESET = "PASSWORD_RESET"
    REMITTANCE_IN = "REMITTANCE_IN"
    RULES_UPDATE = "RULES_UPDATE"
    SALARY_CREDIT = "SALARY_CREDIT"
    SESSION_END = "SESSION_END"
    SESSION_START = "SESSION_START"
    SIM_SWAP = "SIM_SWAP"
    TRANSFER = "TRANSFER"


MONEY_IN_EVENT_TYPES: frozenset[str] = frozenset(
    {EventType.SALARY_CREDIT.value, EventType.REMITTANCE_IN.value}
)
MONEY_OUT_EVENT_TYPES: frozenset[str] = frozenset(
    {
        EventType.TRANSFER.value,
        EventType.MFS_CASHOUT.value,
        EventType.CARD_TXN.value,
        EventType.BILL_PAY.value,
    }
)
MONEY_EVENT_TYPES: frozenset[str] = MONEY_IN_EVENT_TYPES | MONEY_OUT_EVENT_TYPES


class CustomerSegment(StrEnum):
    STUDENT = "STUDENT"
    SALARIED = "SALARIED"
    BUSINESS = "BUSINESS"
    ELDERLY = "ELDERLY"
    EXPAT_FAMILY = "EXPAT_FAMILY"
    GENERAL = "GENERAL"


class AgeBand(StrEnum):
    AGE_18_25 = "18-25"
    AGE_26_35 = "26-35"
    AGE_36_45 = "36-45"
    AGE_46_59 = "46-59"
    AGE_60_PLUS = "60+"


class TransferRail(StrEnum):
    NPSB = "NPSB"
    BEFTN = "BEFTN"
    RTGS = "RTGS"
    INTERNAL = "INTERNAL"


class CardEntryMode(StrEnum):
    ONLINE = "ONLINE"
    POS = "POS"


class AnalystVerdictValue(StrEnum):
    FRAUD = "FRAUD"
    LEGIT = "LEGIT"


class RuleDecision(StrEnum):
    APPROVE = "APPROVE"
    HOLD = "HOLD"
    DECLINE = "DECLINE"


class RuleReason(StrEnum):
    ACCOUNT_TAKEOVER = "ACCOUNT_TAKEOVER"
    MULE_ACTIVITY = "MULE_ACTIVITY"
    SOCIAL_ENGINEERING_SCAM = "SOCIAL_ENGINEERING_SCAM"
    CARD_TESTING = "CARD_TESTING"
    DORMANT_REACTIVATION = "DORMANT_REACTIVATION"
    NONE = "NONE"


CustomerSegmentLiteral = Literal[
    "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"
]
AgeBandLiteral = Literal["18-25", "26-35", "36-45", "46-59", "60+"]
TransferRailLiteral = Literal["NPSB", "BEFTN", "RTGS", "INTERNAL"]
CardEntryModeLiteral = Literal["ONLINE", "POS"]
AnalystVerdictLiteral = Literal["FRAUD", "LEGIT"]
RuleDecisionLiteral = Literal["APPROVE", "HOLD", "DECLINE"]
RuleReasonLiteral = Literal[
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
]


class StrictIgnoreModel(BaseModel):
    """Base model permitting extra unspecified fields while enforcing strict JSON types."""

    model_config = ConfigDict(extra="ignore", strict=True)


# ---------------------------------------------------------------------------
# Nested blocks (§7.5 - §7.7)
# ---------------------------------------------------------------------------


class CustomerBlock(StrictIgnoreModel):
    id: NonEmptyStrictStr
    segment: CustomerSegmentLiteral
    age_band: AgeBandLiteral
    account_age_days: NonNegativeStrictInt
    last_active_days: NonNegativeStrictInt
    avg_monthly_out: NonNegativeStrictInt
    home_geo: NonEmptyStrictStr


class CounterpartyBlock(StrictIgnoreModel):
    account_id: NonEmptyStrictStr
    bank: NonEmptyStrictStr
    name: NonEmptyStrictStr
    # Key is required; value may be YYYY-MM-DD or null (§7.6)
    first_seen: IsoDateStr | None

    @property
    def first_seen_date(self) -> date | None:
        return parse_iso_date(self.first_seen) if self.first_seen is not None else None


class BeneficiaryBlock(StrictIgnoreModel):
    account_id: NonEmptyStrictStr
    bank: NonEmptyStrictStr
    name: NonEmptyStrictStr


class MerchantBlock(StrictIgnoreModel):
    id: NonEmptyStrictStr
    category: NonEmptyStrictStr
    country: NonEmptyStrictStr


class SessionAccountConfig(StrictIgnoreModel):
    account_id: NonEmptyStrictStr
    customer_id: NonEmptyStrictStr
    balance: NonNegativeStrictInt


class RulesetDefaultConfig(StrictIgnoreModel):
    decision: RuleDecisionLiteral
    reason: RuleReasonLiteral


class RuleInputConfig(StrictIgnoreModel):
    id: NonEmptyStrictStr
    priority: StrictInt
    enabled: StrictBool
    text: StrictStr


class RulesetConfig(StrictIgnoreModel):
    version: NonEmptyStrictStr
    default: RulesetDefaultConfig
    rules: list[RuleInputConfig]


class SessionConfig(StrictIgnoreModel):
    night_start: BstTimestampStr
    night_end: BstTimestampStr
    hold_capacity_per_hour: NonNegativeStrictInt
    gap_timeout_ms: PositiveStrictInt
    accounts: list[SessionAccountConfig]
    rules: RulesetConfig

    @model_validator(mode="after")
    def _validate_night_window(self) -> "SessionConfig":
        start_dt = parse_bst_timestamp(self.night_start)
        end_dt = parse_bst_timestamp(self.night_end)
        if end_dt < start_dt:
            raise ValueError("night_end cannot be earlier than night_start")
        return self


# ---------------------------------------------------------------------------
# Common Event Envelope (§7.2)
# ---------------------------------------------------------------------------


class BaseEvent(StrictIgnoreModel):
    session_id: NonEmptyStrictStr
    seq: PositiveStrictInt
    type: NonEmptyStrictStr
    ts: BstTimestampStr
    received_at: BstTimestampStr

    @model_validator(mode="after")
    def _validate_received_after_ts(self) -> "BaseEvent":
        ts_dt = parse_bst_timestamp(self.ts)
        received_dt = parse_bst_timestamp(self.received_at)
        if received_dt < ts_dt:
            raise ValueError("received_at cannot be earlier than ts")
        return self

    @property
    def ts_dt(self) -> datetime:
        return parse_bst_timestamp(self.ts)

    @property
    def received_at_dt(self) -> datetime:
        return parse_bst_timestamp(self.received_at)


# ---------------------------------------------------------------------------
# All 15 Official Event Models (§7.3)
# ---------------------------------------------------------------------------


class AnalystVerdictEvent(BaseEvent):
    type: Literal["ANALYST_VERDICT"]
    ref_seq: PositiveStrictInt
    verdict: AnalystVerdictLiteral


class BeneficiaryAddEvent(BaseEvent):
    type: Literal["BENEFICIARY_ADD"]
    customer: CustomerBlock
    beneficiary: BeneficiaryBlock


class BillPayEvent(BaseEvent):
    type: Literal["BILL_PAY"]
    customer: CustomerBlock
    account_id: NonEmptyStrictStr
    amount: PositiveStrictInt
    biller_category: NonEmptyStrictStr


class CardTxnEvent(BaseEvent):
    type: Literal["CARD_TXN"]
    customer: CustomerBlock
    account_id: NonEmptyStrictStr
    amount: PositiveStrictInt
    card_id: NonEmptyStrictStr
    merchant: MerchantBlock
    entry_mode: CardEntryModeLiteral


class DeviceChangeEvent(BaseEvent):
    type: Literal["DEVICE_CHANGE"]
    customer: CustomerBlock
    old_device_id: NonEmptyStrictStr
    new_device_id: NonEmptyStrictStr


class LoginEvent(BaseEvent):
    type: Literal["LOGIN"]
    customer: CustomerBlock
    device_id: NonEmptyStrictStr
    geo: NonEmptyStrictStr
    success: StrictBool


class MfsCashoutEvent(BaseEvent):
    type: Literal["MFS_CASHOUT"]
    customer: CustomerBlock
    account_id: NonEmptyStrictStr
    amount: PositiveStrictInt
    agent_id: NonEmptyStrictStr
    geo: NonEmptyStrictStr
    memo: StrictStr | None = None


class PasswordResetEvent(BaseEvent):
    type: Literal["PASSWORD_RESET"]
    customer: CustomerBlock
    device_id: NonEmptyStrictStr
    method: NonEmptyStrictStr


class RemittanceInEvent(BaseEvent):
    type: Literal["REMITTANCE_IN"]
    customer: CustomerBlock
    account_id: NonEmptyStrictStr
    amount: PositiveStrictInt
    source_country: NonEmptyStrictStr


class RulesUpdateEvent(BaseEvent):
    type: Literal["RULES_UPDATE"]
    rules: RulesetConfig


class SalaryCreditEvent(BaseEvent):
    type: Literal["SALARY_CREDIT"]
    customer: CustomerBlock
    account_id: NonEmptyStrictStr
    amount: PositiveStrictInt
    source: NonEmptyStrictStr


class SessionEndEvent(BaseEvent):
    type: Literal["SESSION_END"]


class SessionStartEvent(BaseEvent):
    type: Literal["SESSION_START"]
    config: SessionConfig


class SimSwapEvent(BaseEvent):
    type: Literal["SIM_SWAP"]
    customer: CustomerBlock


class TransferEvent(BaseEvent):
    type: Literal["TRANSFER"]
    customer: CustomerBlock
    account_id: NonEmptyStrictStr
    amount: PositiveStrictInt
    rail: TransferRailLiteral
    device_id: NonEmptyStrictStr
    geo: NonEmptyStrictStr
    counterparty: CounterpartyBlock
    memo: StrictStr | None = None


NightWatchEvent = Union[
    AnalystVerdictEvent,
    BeneficiaryAddEvent,
    BillPayEvent,
    CardTxnEvent,
    DeviceChangeEvent,
    LoginEvent,
    MfsCashoutEvent,
    PasswordResetEvent,
    RemittanceInEvent,
    RulesUpdateEvent,
    SalaryCreditEvent,
    SessionEndEvent,
    SessionStartEvent,
    SimSwapEvent,
    TransferEvent,
]

EVENT_MODEL_MAP: dict[str, type[BaseEvent]] = {
    EventType.ANALYST_VERDICT.value: AnalystVerdictEvent,
    EventType.BENEFICIARY_ADD.value: BeneficiaryAddEvent,
    EventType.BILL_PAY.value: BillPayEvent,
    EventType.CARD_TXN.value: CardTxnEvent,
    EventType.DEVICE_CHANGE.value: DeviceChangeEvent,
    EventType.LOGIN.value: LoginEvent,
    EventType.MFS_CASHOUT.value: MfsCashoutEvent,
    EventType.PASSWORD_RESET.value: PasswordResetEvent,
    EventType.REMITTANCE_IN.value: RemittanceInEvent,
    EventType.RULES_UPDATE.value: RulesUpdateEvent,
    EventType.SALARY_CREDIT.value: SalaryCreditEvent,
    EventType.SESSION_END.value: SessionEndEvent,
    EventType.SESSION_START.value: SessionStartEvent,
    EventType.SIM_SWAP.value: SimSwapEvent,
    EventType.TRANSFER.value: TransferEvent,
}
