from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import get_db_session, get_db_session_factory
from app.engine.sequencer import SequenceCoordinator
from app.repositories.health_repository import HealthRepository
from app.services.event_validator import EventValidator
from app.services.health_service import HealthService
from app.services.session_service import SessionService

DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]
DbSessionFactoryDep = Annotated[
    async_sessionmaker[AsyncSession], Depends(get_db_session_factory)
]


def get_health_repository(session: DbSessionDep) -> HealthRepository:
    """Provide HealthRepository bound to the current request AsyncSession."""
    return HealthRepository(session=session)


HealthRepositoryDep = Annotated[HealthRepository, Depends(get_health_repository)]


def get_health_service(repository: HealthRepositoryDep) -> HealthService:
    """Provide HealthService with injected HealthRepository."""
    return HealthService(repository=repository)


HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]


def get_event_validator() -> EventValidator:
    """Provide stateless EventValidator."""
    return EventValidator()


EventValidatorDep = Annotated[EventValidator, Depends(get_event_validator)]


def get_session_service(
    session: DbSessionDep,
    validator: EventValidatorDep,
) -> SessionService:
    """Provide SessionService bound to the current request AsyncSession."""
    return SessionService(db_session=session, validator=validator)


SessionServiceDep = Annotated[SessionService, Depends(get_session_service)]


def get_app_sequence_coordinator(request: Request) -> SequenceCoordinator:
    """Provide the application-scoped SequenceCoordinator."""
    return request.app.state.sequence_coordinator


SequenceCoordinatorDep = Annotated[
    SequenceCoordinator, Depends(get_app_sequence_coordinator)
]
