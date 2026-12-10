import logging

from app.repositories.health_repository import HealthRepository
from app.schemas.health import HealthResponse

logger = logging.getLogger(__name__)


class HealthService:
    """Business logic for application readiness and health verification."""

    def __init__(self, repository: HealthRepository) -> None:
        self._repository = repository

    async def check_health(self) -> HealthResponse:
        """Verify database connectivity and return canonical health response."""
        is_connected = await self._repository.ping()
        if not is_connected:
            logger.error("Database connectivity check returned unexpected result")
            raise RuntimeError("Database ping failed")
        return HealthResponse(status="ok")
