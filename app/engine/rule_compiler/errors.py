from app.core.exceptions import CompilationFailedError


class RuleCompilationError(CompilationFailedError):
    """Raised when natural-language rule text cannot be deterministically compiled."""

    pass
