from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from app.models.user import User
from app.routers.auth import DatabaseSession, get_current_user
from app.schemas.github import (
    ConnectionStatus, DisconnectResult, IssuePage, IssueState, OAuthCallback, OAuthStart, ProjectCreate,
    ProjectIdentity, Repository,
)
from app.services import indexing
from app.services.github import GitHubService

router = APIRouter(tags=["github and projects"])
CurrentUser = Annotated[User, Depends(get_current_user)]


def github_service(request: Request, response: Response, db: DatabaseSession) -> GitHubService:
    response.headers["Cache-Control"] = "no-store"
    return GitHubService(db, request.app.state.settings, request.app.state.github_client)


Service = Annotated[GitHubService, Depends(github_service)]


@router.get("/github/connection")
def connection(user: CurrentUser, service: Service) -> ConnectionStatus:
    return service.status(user.id)


@router.post("/github/connect")
def start_connection(user: CurrentUser, service: Service) -> OAuthStart:
    return service.start(user.id)


@router.post("/github/connect/complete")
def complete_connection(data: OAuthCallback, user: CurrentUser, service: Service) -> ConnectionStatus:
    return service.complete(user.id, data.state.get_secret_value(), data.code.get_secret_value())


@router.delete("/github/connection")
def disconnect(user: CurrentUser, service: Service) -> DisconnectResult:
    with indexing.build_lock, indexing.reader_lock:
        service.lock_user(user.id)
        for project in service.projects(user.id):
            indexing.purge(service, project.id)
        from app.services.chats import invalidate
        invalidate(service.db, user=user.id)
        return service.disconnect(user.id)


@router.get("/github/repositories")
def repositories(user: CurrentUser, service: Service) -> list[Repository]:
    return service.repositories(user.id)


@router.get("/projects")
def projects(user: CurrentUser, service: Service) -> list[ProjectIdentity]:
    return [ProjectIdentity.model_validate(project) for project in service.projects(user.id)]


@router.post("/projects", status_code=201)
def create_project(data: ProjectCreate, user: CurrentUser, service: Service) -> ProjectIdentity:
    return ProjectIdentity.model_validate(service.create_project(user.id, data.repository_id))


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: UUID, user: CurrentUser, service: Service) -> None:
    with indexing.build_lock, indexing.reader_lock:
        service.lock_user(user.id)
        service.project(user.id, project_id)
        service.delete_project(user.id, project_id)


@router.get("/projects/{project_id}/issues")
def issues(project_id: UUID, user: CurrentUser, service: Service, state: IssueState = "open",
           page: Annotated[int, Query(ge=1, le=2**31 - 1)] = 1) -> IssuePage:
    return service.issues(user.id, project_id, state, page)
