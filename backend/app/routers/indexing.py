from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query, Request

from app.retrieval.search import read, search
from app.routers.github import CurrentUser, Service
from app.schemas.indexing import IndexStatus, SearchRequest, SearchResponse, Source
from app.services import indexing
from app.services.github import GitHubService
from app.services.github_client import GitHubError

router = APIRouter(prefix="/projects/{project_id}", tags=["repository indexing"])


def enqueue(request: Request, tasks: BackgroundTasks, service: GitHubService, user_id: UUID,
            project_id: UUID, refresh: bool) -> IndexStatus:
    job_id = indexing.schedule(service, user_id, project_id, refresh)
    tasks.add_task(indexing.run_job, request.app.state.session_factory, service.settings,
                   service.client, user_id, job_id)
    return indexing.status(service.db, project_id)


@router.post("/index", status_code=202)
def index(project_id: UUID, request: Request, tasks: BackgroundTasks, user: CurrentUser, service: Service) -> IndexStatus:
    return enqueue(request, tasks, service, user.id, project_id, False)


@router.post("/refresh", status_code=202)
def refresh(project_id: UUID, request: Request, tasks: BackgroundTasks, user: CurrentUser, service: Service) -> IndexStatus:
    return enqueue(request, tasks, service, user.id, project_id, True)


@router.get("/index/status")
def status(project_id: UUID, user: CurrentUser, service: Service) -> IndexStatus:
    service.project(user.id, project_id)
    return indexing.status(service.db, project_id)


@router.post("/search")
def hybrid_search(project_id: UUID, data: SearchRequest, user: CurrentUser, service: Service) -> SearchResponse:
    with indexing.authorized_snapshot(service, user.id, project_id) as row:
        return search(service.settings, row, data)


@router.get("/source")
def source(project_id: UUID, user: CurrentUser, service: Service,
           commit_sha: str = Query(pattern=r"^[0-9a-f]{40}$"), file_path: str = Query(min_length=1, max_length=4096),
           start_line: int = Query(ge=1), end_line: int = Query(ge=1)) -> Source:
    with indexing.authorized_snapshot(service, user.id, project_id) as row:
        if row.commit_sha != commit_sha:
            raise GitHubError(410, "This snapshot is no longer available.")
        result = read(service.settings, row, file_path, start_line, end_line)
        if not result:
            raise GitHubError(404, "Source range unavailable.")
        return result
