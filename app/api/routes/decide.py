from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.api.deps import (
    DbSessionFactoryDep,
    EventValidatorDep,
    SequenceCoordinatorDep,
)

router = APIRouter(tags=["decide"])


@router.post("/decide")
async def decide(
    request: Request,
    validator: EventValidatorDep,
    session_factory: DbSessionFactoryDep,
    sequencer: SequenceCoordinatorDep,
) -> JSONResponse:
    """Validate, sequence, and process one Night Watch event synchronously."""
    raw_body = await request.body()
    raw_payload, event = validator.parse_and_validate(raw_body)
    result = await sequencer.handle_event(
        session_factory=session_factory,
        validator=validator,
        raw_payload=raw_payload,
        event=event,
    )
    return JSONResponse(status_code=result.status_code, content=result.body)
