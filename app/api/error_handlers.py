import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.exceptions import ErrorCode, NightWatchError

logger = logging.getLogger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    """Register global exception handlers so FastAPI defaults and stack traces never leak."""

    @app.exception_handler(NightWatchError)
    async def _night_watch_error_handler(
        _request: Request, exc: NightWatchError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.code.value},
        )

    @app.exception_handler(RequestValidationError)
    async def _request_validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        for err in exc.errors():
            err_type = err.get("type", "")
            if err_type == "json_invalid":
                return JSONResponse(
                    status_code=400,
                    content={"error": ErrorCode.MALFORMED_JSON.value},
                )
            if err_type == "missing" or err.get("input", "__NOT_NONE__") is None:
                return JSONResponse(
                    status_code=400,
                    content={"error": ErrorCode.MISSING_FIELD.value},
                )
        return JSONResponse(
            status_code=400,
            content={"error": ErrorCode.INVALID_FIELD.value},
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        logger.exception(
            "Unhandled server exception",
            extra={"path": request.url.path, "method": request.method},
            exc_info=exc,
        )
        return JSONResponse(
            status_code=500,
            content={"error": "INTERNAL_SERVER_ERROR"},
        )
