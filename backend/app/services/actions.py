import asyncio
from datetime import timedelta
from uuid import UUID

from fastmcp import Client
from sqlalchemy import select, update

from app.mcp.github import approved_issue_mcp
from app.models.chat import Action, Chat, Message, now
from app.schemas.chat import ActionInfo, Payload
from app.services.chats import ensure_idle, owned
from app.services.github import GitHubService
from app.services.github_client import GitHubError
from app.services.indexing import active, reader_lock


def propose(service: GitHubService, user: UUID, chat: Chat, message: Message, payloads: list[Payload]) -> list[Action]:
    db = service.db
    if not payloads or not message.issue_number:
        return []
    project = service.project(user, chat.project_id)
    slug, _ = service.authorized_repository(user, project.id)
    db.execute(update(Action).where(Action.chat_id == chat.id, Action.status == "pending").values(status="stale"))
    rows = [Action(chat_id=chat.id, message_id=message.id, user_id=user, repository_id=project.repository_id,
                   repository=slug, issue_number=message.issue_number, payload=p.model_dump(),
                   commit_sha=message.commit_sha, expires_at=now() + timedelta(minutes=service.settings.action_ttl_minutes))
            for p in payloads]
    db.add_all(rows)
    return rows


def list_actions(service: GitHubService, chat: Chat) -> list[Action]:
    db = service.db
    db.execute(update(Action).where(Action.chat_id == chat.id, Action.status == "pending",
                                   Action.expires_at <= now()).values(status="expired"))
    db.commit()
    return list(db.scalars(select(Action).where(Action.chat_id == chat.id).order_by(Action.expires_at)))


def decide(service: GitHubService, user: UUID, project: UUID, chat_id: UUID, action_id: UUID,
           approve: bool) -> ActionInfo:
    db = service.db
    # Match the lock order used by refresh, disconnect and project deletion.
    with reader_lock:
        service.lock_user(user)
        chat = owned(service, user, project, chat_id, lock=True)
        ensure_idle(db, chat_id)
        action = db.scalar(select(Action).where(Action.id == action_id, Action.user_id == user,
                                                 Action.chat_id == chat.id).with_for_update())
        if not action:
            raise GitHubError(404, "Action not found.")
        if action.status != "pending":
            raise GitHubError(409, "Action no longer pending.")
        snapshot = active(db, project)
        slug, token = service.authorized_repository(user, project)
        if (action.expires_at <= now() or not snapshot or snapshot.commit_sha != action.commit_sha
                or action.repository != slug or action.repository_id != service.project(user, project).repository_id
                or action.issue_number != chat.issue_number):
            action.status = "stale"
            db.commit()
            raise GitHubError(409, "Action expired or destination changed.")
        if not approve:
            action.status = "rejected"
            db.commit()
            return ActionInfo.model_validate(action)
        payload = Payload.model_validate(action.payload)
        issue = service.client.issue(slug, token, action.issue_number)
        if issue.number != action.issue_number or action.expires_at <= now():
            raise GitHubError(409, "Issue changed or approval expired.")
        action.status = "executing"
        db.commit()  # Durable claim before any remote side effect.
        server = approved_issue_mcp(service.client, slug, token, issue.number, payload.kind, payload.value)
        try:
            action.status = asyncio.run(dispatch(server))
        except Exception:
            action.status = "unknown"
        action.result = {
            "succeeded": "GitHub accepted the action.",
            "failed": "GitHub rejected the action. Check issue permissions and label names.",
            "unknown": "Outcome unknown. Check GitHub before requesting another action.",
        }[action.status]
        db.commit()
        return ActionInfo.model_validate(action)


async def dispatch(server) -> str:
    async with Client(server) as client:
        result = await client.call_tool("execute_approved_action", {})
        return result.data if result.data in ("succeeded", "failed") else "unknown"
