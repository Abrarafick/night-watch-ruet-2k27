from collections.abc import AsyncIterator

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import dispose_db_manager, get_db_manager
from app.main import app


@pytest.fixture(scope="session", autouse=True)
async def _cleanup_db_manager() -> AsyncIterator[None]:
    """Ensure the async SQLAlchemy engine pool is disposed cleanly after tests."""
    yield
    await dispose_db_manager()


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """Provide an AsyncSession connected to the configured PostgreSQL database."""
    db_manager = get_db_manager()
    async for session in db_manager.get_session():
        yield session


@pytest.fixture
async def async_client() -> AsyncIterator[AsyncClient]:
    """Provide an async HTTPX client wired to the FastAPI application with lifespan."""
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
