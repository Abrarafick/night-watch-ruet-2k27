from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class HealthRepository:
    """Data-access layer for database connectivity checks."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ping(self) -> bool:
        """Execute a lightweight query to confirm PostgreSQL connectivity."""
        result = await self._session.execute(text("SELECT 1"))
        return result.scalar_one() == 1
