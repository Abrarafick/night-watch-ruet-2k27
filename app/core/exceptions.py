from enum import StrEnum


class ErrorCode(StrEnum):
    """Official Night Watch API error codes (Problem Statement §8.4)."""

    MALFORMED_JSON = "MALFORMED_JSON"
    MISSING_FIELD = "MISSING_FIELD"
    INVALID_FIELD = "INVALID_FIELD"
    UNKNOWN_TYPE = "UNKNOWN_TYPE"
    UNKNOWN_SESSION = "UNKNOWN_SESSION"
    UNKNOWN_ACCOUNT = "UNKNOWN_ACCOUNT"
    PAYLOAD_MISMATCH = "PAYLOAD_MISMATCH"
    STALE_SEQ = "STALE_SEQ"
    COMPILATION_FAILED = "COMPILATION_FAILED"


class NightWatchError(Exception):
    """Base domain error mapped directly to an official HTTP status and error code."""

    def __init__(self, status_code: int, code: ErrorCode, detail: str | None = None) -> None:
        super().__init__(detail or code.value)
        self.status_code = status_code
        self.code = code
        self.detail = detail


class MalformedJsonError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(400, ErrorCode.MALFORMED_JSON, detail)


class MissingFieldError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(400, ErrorCode.MISSING_FIELD, detail)


class InvalidFieldError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(400, ErrorCode.INVALID_FIELD, detail)


class UnknownTypeError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(400, ErrorCode.UNKNOWN_TYPE, detail)


class UnknownSessionError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(400, ErrorCode.UNKNOWN_SESSION, detail)


class UnknownAccountError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(400, ErrorCode.UNKNOWN_ACCOUNT, detail)


class PayloadMismatchError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(409, ErrorCode.PAYLOAD_MISMATCH, detail)


class StaleSeqError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(409, ErrorCode.STALE_SEQ, detail)


class CompilationFailedError(NightWatchError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(422, ErrorCode.COMPILATION_FAILED, detail)
