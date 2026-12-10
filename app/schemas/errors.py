from pydantic import BaseModel, ConfigDict


class ErrorResponse(BaseModel):
    """Canonical Night Watch error response body: {"error": "<CODE>"}."""

    model_config = ConfigDict(frozen=True)

    error: str
