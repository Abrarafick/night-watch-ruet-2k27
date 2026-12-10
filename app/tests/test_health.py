import subprocess
import sys

from httpx import AsyncClient
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import create_app


@pytest.mark.asyncio
async def test_application_starts_successfully() -> None:
    """FastAPI application factory constructs app with /health route registered."""
    application = create_app()
    openapi_paths = application.openapi()["paths"]
    assert "/health" in openapi_paths
    assert "get" in openapi_paths["/health"]


@pytest.mark.asyncio
async def test_database_connects_successfully(db_session: AsyncSession) -> None:
    """Async SQLAlchemy connects to PostgreSQL and executes SELECT 1."""
    result = await db_session.execute(text("SELECT 1"))
    assert result.scalar_one() == 1


@pytest.mark.asyncio
async def test_health_endpoint_returns_ok(async_client: AsyncClient) -> None:
    """GET /health returns HTTP 200 with exact canonical payload {"status":"ok"}."""
    response = await async_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_alembic_migration_runs_head() -> None:
    """Alembic upgrade head runs cleanly against the configured PostgreSQL database."""
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, f"Alembic failed:\n{completed.stdout}\n{completed.stderr}"
