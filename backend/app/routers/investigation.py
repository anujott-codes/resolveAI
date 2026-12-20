from uuid import UUID

from fastapi import APIRouter, Request

from app.agent.tools import Investigation
from app.routers.github import CurrentUser, Service
from app.schemas.investigation import InvestigationRequest, InvestigationResponse
from app.services.investigation import investigate_project

router = APIRouter(prefix="/projects/{project_id}", tags=["investigation"])


@router.post("/investigate")
async def investigation(project_id: UUID, data: InvestigationRequest, request: Request,
                        user: CurrentUser, service: Service) -> InvestigationResponse:
    run = Investigation(user.id, project_id, request.app.state.session_factory, service.settings, service.client)
    return await investigate_project(run, data)
