from asyncio import to_thread
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.agent.tools import Investigation
from app.models.chat import Chat, now
from app.routers.github import CurrentUser, Service
from app.schemas.chat import ActionInfo, ChatInfo, MessageInfo, Rename, Turn
from app.services import actions, chats
from app.services.conversation import events
from app.services.github_client import GitHubError

router = APIRouter(prefix="/projects/{project_id}/chats", tags=["chats"])


@router.post("", status_code=201, response_model=ChatInfo)
def create(project_id: UUID, user: CurrentUser, service: Service):
    identity = chats.account(service, user.id, project_id)
    row = Chat(project_id=project_id, github_user_id=identity)
    service.db.add(row)
    service.db.commit()
    return row


@router.get("", response_model=list[ChatInfo])
def listing(project_id: UUID, user: CurrentUser, service: Service):
    identity = chats.account(service, user.id, project_id)
    return list(service.db.scalars(select(Chat).where(Chat.project_id == project_id,
        Chat.github_user_id == identity).order_by(Chat.updated_at.desc(), Chat.id)))


@router.get("/{chat_id}", response_model=ChatInfo)
def get(project_id: UUID, chat_id: UUID, user: CurrentUser, service: Service):
    return chats.owned(service, user.id, project_id, chat_id)


@router.patch("/{chat_id}", response_model=ChatInfo)
def rename(project_id: UUID, chat_id: UUID, data: Rename, user: CurrentUser, service: Service):
    row = chats.owned(service, user.id, project_id, chat_id, lock=True)
    row.title, row.title_source, row.updated_at = data.title, "manual", now()
    service.db.commit()
    return row


@router.delete("/{chat_id}", status_code=204)
def delete(project_id: UUID, chat_id: UUID, user: CurrentUser, service: Service) -> None:
    row = chats.owned(service, user.id, project_id, chat_id, lock=True)
    chats.clear_thread(service.db, row.id)
    service.db.delete(row)
    service.db.commit()


@router.get("/{chat_id}/messages", response_model=list[MessageInfo])
def messages(project_id: UUID, chat_id: UUID, user: CurrentUser, service: Service,
             limit: int = Query(50, ge=1, le=100), before: int | None = Query(None, ge=1)):
    chats.owned(service, user.id, project_id, chat_id)
    return chats.history(service.db, chat_id, limit, before)


@router.post("/{chat_id}/messages")
def send(project_id: UUID, chat_id: UUID, data: Turn, request: Request, user: CurrentUser, service: Service):
    state = request.app.state
    run = Investigation(user.id, project_id, state.session_factory, service.settings, service.client)
    run.pin()
    chat = chats.owned(service, user.id, project_id, chat_id, lock=True)
    if not service.settings.gemini_api_key:
        raise GitHubError(503, "Configure GEMINI_API_KEY to investigate repositories.")
    run.github_user_id = chat.github_user_id
    question, response = chats.begin(service.db, chat, data, run.snapshot_id)
    for row in (chat, question, response):
        service.db.expunge(row)
    return StreamingResponse(events(run, chat, question, response, state.checkpointer),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/{chat_id}/actions", response_model=list[ActionInfo])
def pending(project_id: UUID, chat_id: UUID, user: CurrentUser, service: Service):
    chat = chats.owned(service, user.id, project_id, chat_id)
    return actions.list_actions(service, chat)


@router.post("/{chat_id}/actions/{action_id}/approve")
async def approve(project_id: UUID, chat_id: UUID, action_id: UUID, request: Request,
                  user: CurrentUser, service: Service) -> ActionInfo:
    if await request.body() or request.query_params:
        raise GitHubError(422, "Approval cannot modify the stored action.")
    return await to_thread(actions.decide, service, user.id, project_id, chat_id, action_id, True)


@router.post("/{chat_id}/actions/{action_id}/reject")
def reject(project_id: UUID, chat_id: UUID, action_id: UUID, user: CurrentUser, service: Service) -> ActionInfo:
    return actions.decide(service, user.id, project_id, chat_id, action_id, False)
