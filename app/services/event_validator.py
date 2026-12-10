import json
from typing import Any

from pydantic import ValidationError

from app.core.exceptions import (
    InvalidFieldError,
    MalformedJsonError,
    MissingFieldError,
    UnknownAccountError,
    UnknownSessionError,
    UnknownTypeError,
)
from app.schemas.events import (
    EVENT_MODEL_MAP,
    MONEY_EVENT_TYPES,
    EventType,
    NightWatchEvent,
    TransferEvent,
    TransferRail,
)


class EventValidator:
    """Stateless validator enforcing Night Watch §7 and §8.4 contract."""

    def parse_raw_json(self, raw_body: bytes) -> dict[str, Any]:
        """Decode raw HTTP body bytes into a JSON object or raise MALFORMED_JSON."""
        try:
            text = raw_body.decode("utf-8")
            parsed = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MalformedJsonError("Request body is not valid UTF-8 JSON") from exc

        if not isinstance(parsed, dict):
            raise MalformedJsonError("Request body must be a JSON object")
        return parsed

    def validate_event_dict(self, payload: dict[str, Any]) -> NightWatchEvent:
        """Validate a parsed JSON object against the exact event type model."""
        if "type" not in payload or payload["type"] is None:
            raise MissingFieldError("Missing required field: type")

        raw_type = payload["type"]
        if not isinstance(raw_type, str):
            raise InvalidFieldError("Field 'type' must be a string")

        model_cls = EVENT_MODEL_MAP.get(raw_type)
        if model_cls is None:
            raise UnknownTypeError(f"Unknown event type: {raw_type}")

        try:
            return model_cls.model_validate(payload)  # type: ignore[return-value]
        except ValidationError as exc:
            self._raise_classified_error(exc)

    def parse_and_validate(self, raw_body: bytes) -> tuple[dict[str, Any], NightWatchEvent]:
        """Parse raw bytes and return (raw_payload, validated_event)."""
        raw_payload = self.parse_raw_json(raw_body)
        event = self.validate_event_dict(raw_payload)
        return raw_payload, event

    def validate_session_and_accounts(
        self,
        event: NightWatchEvent,
        known_account_ids: set[str] | None,
    ) -> None:
        """Validate session existence and account membership without mutating state.

        Args:
            event: Already schema-validated event.
            known_account_ids: Set of account_ids registered in config.accounts for
                event.session_id, or None if the session has had no SESSION_START.
        """
        if event.type == EventType.SESSION_START.value:
            return

        if known_account_ids is None:
            raise UnknownSessionError(f"Unknown session: {event.session_id}")

        if event.type in MONEY_EVENT_TYPES:
            account_id: str = getattr(event, "account_id")
            if account_id not in known_account_ids:
                raise UnknownAccountError(f"Unknown account: {account_id}")

            if isinstance(event, TransferEvent) and event.rail == TransferRail.INTERNAL.value:
                cp_account_id = event.counterparty.account_id
                if cp_account_id not in known_account_ids:
                    raise UnknownAccountError(
                        f"Unknown INTERNAL counterparty account: {cp_account_id}"
                    )

    @staticmethod
    def _raise_classified_error(exc: ValidationError) -> None:
        """Map Pydantic ValidationError to exact MISSING_FIELD vs INVALID_FIELD."""
        for err in exc.errors():
            err_type = err.get("type", "")
            err_input = err.get("input", "__NOT_NONE__")
            if err_type == "missing" or err_input is None:
                loc = ".".join(str(part) for part in err.get("loc", ()))
                raise MissingFieldError(f"Missing or null required field: {loc}") from exc

        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(part) for part in first.get("loc", ()))
        msg = first.get("msg", "Invalid field")
        raise InvalidFieldError(f"Invalid field '{loc}': {msg}") from exc
