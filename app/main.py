from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI

from app.api.error_handlers import register_exception_handlers
from app.api.routes import decide_router, health_router
from app.core.config import get_settings
from app.core.database import dispose_db_manager, get_db_manager
from app.core.logging import configure_logging
from app.engine.sequencer import SequenceCoordinator

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage startup initialization and clean shutdown of resources."""
    settings = get_settings()
    configure_logging(settings.log_level)
    get_db_manager()
    logger.info("Night Watch service starting", extra={"app_env": settings.app_env})
    try:
        yield
    finally:
        await dispose_db_manager()
        logger.info("Night Watch service stopped")


def create_app() -> FastAPI:
    """Application factory for the Night Watch FastAPI service."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None if settings.is_production else "/redoc",
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    app.state.sequence_coordinator = SequenceCoordinator()
    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(decide_router)
    return app


app = create_app()
