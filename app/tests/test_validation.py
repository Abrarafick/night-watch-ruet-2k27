from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db_session_factory
from app.core.exceptions import (
    ErrorCode,
    InvalidFieldError,
    MalformedJsonError,
    MissingFieldError,
    UnknownAccountError,
    UnknownSessionError,
    UnknownTypeError,
)
from app.main import create_app
from app.models import Base
from app.schemas.events import (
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
)
from app.services.event_validator import EventValidator

validator = EventValidator()


def _base_envelope(event_type: str, seq: int = 2) -> dict[str, Any]:
    return {
        "session_id": "S-001",
        "seq": seq,
        "type": event_type,
        "ts": "2026-12-10T22:40:00+06:00",
        "received_at": "2026-12-10T22:40:02+06:00",
    }


def _customer(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "C-101",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 2,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }
    data.update(overrides)
    return data


def _ruleset() -> dict[str, Any]:
    return {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-01",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 50000 Taka or more, hold it for the analysts as an account takeover, and keep checking the rest.",
            }
        ],
    }


def _valid_events_by_type() -> dict[str, tuple[dict[str, Any], type]]:
    return {
        "ANALYST_VERDICT": (
            {**_base_envelope("ANALYST_VERDICT"), "ref_seq": 1, "verdict": "FRAUD"},
            AnalystVerdictEvent,
        ),
        "BENEFICIARY_ADD": (
            {
                **_base_envelope("BENEFICIARY_ADD"),
                "customer": _customer(),
                "beneficiary": {
                    "account_id": "X-900",
                    "bank": "City Bank",
                    "name": "Karim Enterprise",
                },
            },
            BeneficiaryAddEvent,
        ),
        "BILL_PAY": (
            {
                **_base_envelope("BILL_PAY"),
                "customer": _customer(),
                "account_id": "A-101",
                "amount": 1200,
                "biller_category": "ELECTRICITY",
            },
            BillPayEvent,
        ),
        "CARD_TXN": (
            {
                **_base_envelope("CARD_TXN"),
                "customer": _customer(),
                "account_id": "A-101",
                "amount": 500,
                "card_id": "CARD-4411",
                "merchant": {"id": "M-10", "category": "GROCERY", "country": "BD"},
                "entry_mode": "ONLINE",
            },
            CardTxnEvent,
        ),
        "DEVICE_CHANGE": (
            {
                **_base_envelope("DEVICE_CHANGE"),
                "customer": _customer(),
                "old_device_id": "D-01",
                "new_device_id": "D-02",
            },
            DeviceChangeEvent,
        ),
        "LOGIN": (
            {
                **_base_envelope("LOGIN"),
                "customer": _customer(),
                "device_id": "D-01",
                "geo": "Dhaka",
                "success": False,
            },
            LoginEvent,
        ),
        "MFS_CASHOUT": (
            {
                **_base_envelope("MFS_CASHOUT"),
                "customer": _customer(),
                "account_id": "A-101",
                "amount": 5000,
                "agent_id": "AG-77",
                "geo": "Dhaka",
                "memo": "জরুরি টাকা",
            },
            MfsCashoutEvent,
        ),
        "PASSWORD_RESET": (
            {
                **_base_envelope("PASSWORD_RESET"),
                "customer": _customer(),
                "device_id": "D-01",
                "method": "SMS_OTP",
            },
            PasswordResetEvent,
        ),
        "REMITTANCE_IN": (
            {
                **_base_envelope("REMITTANCE_IN"),
                "customer": _customer(),
                "account_id": "A-101",
                "amount": 75000,
                "source_country": "MY",
            },
            RemittanceInEvent,
        ),
        "RULES_UPDATE": (
            {**_base_envelope("RULES_UPDATE"), "rules": _ruleset()},
            RulesUpdateEvent,
        ),
        "SALARY_CREDIT": (
            {
                **_base_envelope("SALARY_CREDIT"),
                "customer": _customer(),
                "account_id": "A-101",
                "amount": 60000,
                "source": "Byte City Corp",
            },
            SalaryCreditEvent,
        ),
        "SESSION_END": (
            {**_base_envelope("SESSION_END", seq=10)},
            SessionEndEvent,
        ),
        "SESSION_START": (
            {
                **_base_envelope("SESSION_START", seq=1),
                "config": {
                    "night_start": "2026-12-10T22:30:00+06:00",
                    "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": 5,
                    "gap_timeout_ms": 1500,
                    "accounts": [
                        {"account_id": "A-101", "customer_id": "C-101", "balance": 80000}
                    ],
                    "rules": _ruleset(),
                },
            },
            SessionStartEvent,
        ),
        "SIM_SWAP": (
            {**_base_envelope("SIM_SWAP"), "customer": _customer()},
            SimSwapEvent,
        ),
        "TRANSFER": (
            {
                **_base_envelope("TRANSFER"),
                "customer": _customer(),
                "account_id": "A-101",
                "amount": 15000,
                "rail": "NPSB",
                "device_id": "D-01",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "X-771",
                    "bank": "Eastern Bank",
                    "name": "Rakib Traders",
                    "first_seen": None,
                },
                "memo": "invest bonus",
            },
            TransferEvent,
        ),
    }


# ---------------------------------------------------------------------------
# 1. Positive tests for all 15 event types & special valid cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("event_type", list(_valid_events_by_type().keys()))
def test_all_15_event_types_validate_cleanly(event_type: str) -> None:
    payload, expected_cls = _valid_events_by_type()[event_type]
    event = validator.validate_event_dict(payload)
    assert isinstance(event, expected_cls)
    assert event.type == event_type


def test_optional_memo_absent_null_and_empty_string() -> None:
    for event_type in ("TRANSFER", "MFS_CASHOUT"):
        base_payload, _ = _valid_events_by_type()[event_type]

        without_memo = deepcopy(base_payload)
        without_memo.pop("memo", None)
        ev1 = validator.validate_event_dict(without_memo)
        assert ev1.memo is None  # type: ignore[union-attr]

        null_memo = deepcopy(base_payload)
        null_memo["memo"] = None
        ev2 = validator.validate_event_dict(null_memo)
        assert ev2.memo is None  # type: ignore[union-attr]

        empty_memo = deepcopy(base_payload)
        empty_memo["memo"] = ""
        ev3 = validator.validate_event_dict(empty_memo)
        assert ev3.memo == ""  # type: ignore[union-attr]


def test_extra_unspecified_fields_are_permitted_and_ignored() -> None:
    payload, _ = _valid_events_by_type()["TRANSFER"]
    payload["extra_top_level"] = {"foo": "bar"}
    payload["customer"]["extra_customer_field"] = 999
    payload["counterparty"]["extra_cp_field"] = True

    event = validator.validate_event_dict(payload)
    assert isinstance(event, TransferEvent)
    assert not hasattr(event, "extra_top_level")
    assert not hasattr(event.customer, "extra_customer_field")
    assert not hasattr(event.counterparty, "extra_cp_field")


def test_counterparty_first_seen_valid_date_and_large_64bit_amount() -> None:
    payload, _ = _valid_events_by_type()["TRANSFER"]
    payload["counterparty"]["first_seen"] = "2025-06-15"
    payload["amount"] = 10_000_000_000  # exceeds 32-bit int
    payload["customer"]["avg_monthly_out"] = 0

    event = validator.validate_event_dict(payload)
    assert isinstance(event, TransferEvent)
    assert event.amount == 10_000_000_000
    assert event.counterparty.first_seen == "2025-06-15"
    assert event.customer.avg_monthly_out == 0


def test_night_0_all_deliveries_validate_cleanly() -> None:
    night_0_path = Path("Night_Watch_Night_0.json")
    data = json.loads(night_0_path.read_text(encoding="utf-8"))
    for delivery in data["deliveries"]:
        event = validator.validate_event_dict(delivery["event"])
        assert event.session_id == "S-014"


# ---------------------------------------------------------------------------
# 2. Negative unit tests: MALFORMED_JSON, UNKNOWN_TYPE, MISSING_FIELD, INVALID_FIELD
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_body",
    [
        b"",
        b"{bad json",
        b"[]",
        b'"a string"',
        b"123",
        b"null",
        b"true",
        b"\xff\xfe",
    ],
)
def test_malformed_json_errors(raw_body: bytes) -> None:
    with pytest.raises(MalformedJsonError) as exc_info:
        validator.parse_and_validate(raw_body)
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == ErrorCode.MALFORMED_JSON


@pytest.mark.parametrize("bad_type", ["WIRE_TRANSFER", "transfer", "", "UNKNOWN"])
def test_unknown_type_errors(bad_type: str) -> None:
    payload = _base_envelope(bad_type)
    with pytest.raises(UnknownTypeError) as exc_info:
        validator.validate_event_dict(payload)
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == ErrorCode.UNKNOWN_TYPE


@pytest.mark.parametrize("missing_key", ["session_id", "seq", "type", "ts", "received_at"])
def test_missing_or_null_envelope_fields(missing_key: str) -> None:
    payload, _ = _valid_events_by_type()["SESSION_END"]

    absent = deepcopy(payload)
    absent.pop(missing_key)
    with pytest.raises(MissingFieldError):
        validator.validate_event_dict(absent)

    null_val = deepcopy(payload)
    null_val[missing_key] = None
    with pytest.raises(MissingFieldError):
        validator.validate_event_dict(null_val)


def test_missing_counterparty_first_seen_key_is_missing_field() -> None:
    payload, _ = _valid_events_by_type()["TRANSFER"]
    payload["counterparty"].pop("first_seen")
    with pytest.raises(MissingFieldError):
        validator.validate_event_dict(payload)


def test_null_required_event_field_is_missing_field() -> None:
    payload, _ = _valid_events_by_type()["TRANSFER"]
    payload["amount"] = None
    with pytest.raises(MissingFieldError):
        validator.validate_event_dict(payload)


@pytest.mark.parametrize(
    "bad_amount",
    [0, -500, 150.5, "15000", True, False],
)
def test_invalid_amounts(bad_amount: Any) -> None:
    payload, _ = _valid_events_by_type()["TRANSFER"]
    payload["amount"] = bad_amount
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(payload)


@pytest.mark.parametrize(
    "bad_ts",
    [
        "2026-12-10T22:40:00Z",
        "2026-12-10T22:40:00+05:00",
        "2026-12-10T22:40:00.123+06:00",
        "2026-12-10 22:40:00+06:00",
        "2026-02-30T22:40:00+06:00",
        "not-a-timestamp",
        1700000000,
    ],
)
def test_malformed_timestamps(bad_ts: Any) -> None:
    payload, _ = _valid_events_by_type()["SESSION_END"]
    payload["ts"] = bad_ts
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(payload)


def test_received_at_earlier_than_ts_is_invalid() -> None:
    payload, _ = _valid_events_by_type()["SESSION_END"]
    payload["ts"] = "2026-12-10T22:40:10+06:00"
    payload["received_at"] = "2026-12-10T22:40:05+06:00"
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(payload)


def test_invalid_enums_and_strict_types() -> None:
    # Invalid rail
    p1, _ = _valid_events_by_type()["TRANSFER"]
    p1["rail"] = "SWIFT"
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(p1)

    # Invalid entry_mode
    p2, _ = _valid_events_by_type()["CARD_TXN"]
    p2["entry_mode"] = "ATM"
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(p2)

    # Invalid customer segment
    p3, _ = _valid_events_by_type()["LOGIN"]
    p3["customer"]["segment"] = "VIP"
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(p3)

    # Invalid age_band
    p4, _ = _valid_events_by_type()["LOGIN"]
    p4["customer"]["age_band"] = "18-30"
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(p4)

    # Invalid verdict
    p5, _ = _valid_events_by_type()["ANALYST_VERDICT"]
    p5["verdict"] = "SUSPICIOUS"
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(p5)

    # Boolean where int expected (seq)
    p6, _ = _valid_events_by_type()["SESSION_END"]
    p6["seq"] = True
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(p6)

    # Non-string memo
    p7, _ = _valid_events_by_type()["TRANSFER"]
    p7["memo"] = 12345
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(p7)

    # Invalid first_seen date
    p8, _ = _valid_events_by_type()["TRANSFER"]
    p8["counterparty"]["first_seen"] = "10-12-2026"
    with pytest.raises(InvalidFieldError):
        validator.validate_event_dict(p8)


# ---------------------------------------------------------------------------
# 3. Domain checks: UNKNOWN_SESSION and UNKNOWN_ACCOUNT
# ---------------------------------------------------------------------------


def test_unknown_session_and_unknown_account_checks() -> None:
    transfer_payload, _ = _valid_events_by_type()["TRANSFER"]
    transfer_event = validator.validate_event_dict(transfer_payload)

    # No session started -> UNKNOWN_SESSION
    with pytest.raises(UnknownSessionError):
        validator.validate_session_and_accounts(transfer_event, known_account_ids=None)

    # Unknown sender account -> UNKNOWN_ACCOUNT
    with pytest.raises(UnknownAccountError):
        validator.validate_session_and_accounts(transfer_event, known_account_ids={"A-999"})

    # External counterparty on NPSB -> valid
    validator.validate_session_and_accounts(transfer_event, known_account_ids={"A-101"})

    # INTERNAL transfer with unknown counterparty -> UNKNOWN_ACCOUNT
    internal_payload = deepcopy(transfer_payload)
    internal_payload["rail"] = "INTERNAL"
    internal_payload["counterparty"]["account_id"] = "A-999"
    internal_event = validator.validate_event_dict(internal_payload)
    with pytest.raises(UnknownAccountError):
        validator.validate_session_and_accounts(internal_event, known_account_ids={"A-101"})

    # INTERNAL transfer with known counterparty -> valid
    validator.validate_session_and_accounts(internal_event, known_account_ids={"A-101", "A-999"})


# ---------------------------------------------------------------------------
# 4. FastAPI HTTP error contract integration tests (no FastAPI 422 leakage)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_decide_http_error_contract_exact_responses() -> None:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    test_app = create_app()
    test_app.dependency_overrides[get_db_session_factory] = lambda: session_factory

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Initialize S-001 with A-101
        start_ev, _ = _valid_events_by_type()["SESSION_START"]
        r0 = await client.post("/decide", json=start_ev)
        assert r0.status_code == 200
        assert r0.json()["decision"] == "ACK"

        # 400 MALFORMED_JSON
        r1 = await client.post(
            "/decide", content=b"{invalid", headers={"content-type": "application/json"}
        )
        assert r1.status_code == 400
        assert r1.json() == {"error": "MALFORMED_JSON"}

        # 400 UNKNOWN_TYPE
        r2 = await client.post("/decide", json=_base_envelope("NOT_A_TYPE"))
        assert r2.status_code == 400
        assert r2.json() == {"error": "UNKNOWN_TYPE"}

        # 400 MISSING_FIELD
        bad_missing, _ = _valid_events_by_type()["BILL_PAY"]
        bad_missing.pop("biller_category")
        r3 = await client.post("/decide", json=bad_missing)
        assert r3.status_code == 400
        assert r3.json() == {"error": "MISSING_FIELD"}

        # 400 INVALID_FIELD
        bad_invalid, _ = _valid_events_by_type()["BILL_PAY"]
        bad_invalid["amount"] = -10
        r4 = await client.post("/decide", json=bad_invalid)
        assert r4.status_code == 400
        assert r4.json() == {"error": "INVALID_FIELD"}

        # 400 UNKNOWN_SESSION
        unknown_sess, _ = _valid_events_by_type()["SIM_SWAP"]
        unknown_sess["session_id"] = "S-MISSING"
        r5 = await client.post("/decide", json=unknown_sess)
        assert r5.status_code == 400
        assert r5.json() == {"error": "UNKNOWN_SESSION"}

        # 400 UNKNOWN_ACCOUNT
        unknown_acct, _ = _valid_events_by_type()["BILL_PAY"]
        unknown_acct["account_id"] = "A-404"
        r6 = await client.post("/decide", json=unknown_acct)
        assert r6.status_code == 400
        assert r6.json() == {"error": "UNKNOWN_ACCOUNT"}

        # Valid event accepted after invalid events with same seq (no state mutation)
        valid_bill, _ = _valid_events_by_type()["BILL_PAY"]
        r7 = await client.post("/decide", json=valid_bill)
        assert r7.status_code == 200
        assert r7.json()["decision"] == "APPROVE"
        assert r7.json()["balance_after"] == 78800

    await engine.dispose()
