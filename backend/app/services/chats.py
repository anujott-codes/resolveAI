from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.models.chat import Action, Chat, Message, now
from app.models.github import GitHubConnection
from app.schemas.chat import Turn
from app.services.github import GitHubService
from app.services.github_client import GitHubError
from app.services.indexing import active


def account(service: GitHubService, user: UUID, project: UUID) -> int:
    service.authorized_repository(user, project)
    return service.db.get(GitHubConnection, user).github_user_id


def owned(service: GitHubService, user: UUID, project: UUID, chat: UUID, *, lock=False) -> Chat:
    identity = account(service, user, project)
    query = select(Chat).where(Chat.id == chat, Chat.project_id == project, Chat.github_user_id == identity)
    row = service.db.scalar(query.with_for_update() if lock else query)
    if not row:
        raise GitHubError(404, "Chat not found.")
    return row


def history(db: Session, chat: UUID, limit: int, before: int | None = None) -> list[Message]:
    query = select(Message).where(Message.chat_id == chat)
    if before is not None:
        query = query.where(Message.sequence < before)
    return list(db.scalars(query.order_by(Message.sequence.desc()).limit(limit)))[::-1]


def ensure_idle(db: Session, chat: UUID) -> None:
    if db.scalar(select(Message.id).where(Message.chat_id == chat, Message.status == "streaming")) or db.scalar(
        select(Action.id).where(Action.chat_id == chat, Action.status == "executing")
    ):
        raise GitHubError(409, "A response or action is still in progress.")


def begin(db: Session, chat: Chat, data: Turn, snapshot: UUID) -> tuple[Message, Message]:
    # The caller holds the chat row lock until both messages are committed.
    ensure_idle(db, chat.id)
    row = active(db, chat.project_id)
    if not row or row.id != snapshot:
        raise GitHubError(410, "Snapshot changed. Retry your question.")
    number = data.issue_number if "issue_number" in data.model_fields_set else chat.issue_number
    index = db.scalar(select(func.max(Message.sequence)).where(Message.chat_id == chat.id)) or 0
    fields = dict(chat_id=chat.id, issue_number=number, commit_sha=row.commit_sha)
    question = Message(**fields, role="user", content=data.query or f"Investigate issue #{number}",
                       sequence=index + 1, status="completed")
    answer = Message(**fields, role="assistant", sequence=index + 2, status="streaming")
    chat.updated_at = now()
    db.add_all([question, answer])
    db.commit()
    return question, answer


def invalidate(db: Session, *, user: UUID | None = None, project: UUID | None = None) -> None:
    query = update(Action).where(Action.status == "pending")
    if user is not None:
        query = query.where(Action.user_id == user)
    elif project is not None:
        query = query.where(Action.chat_id.in_(select(Chat.id).where(Chat.project_id == project)))
    else:
        raise ValueError("Missing action scope")
    db.execute(query.values(status="stale"))


def recover_chats(db: Session) -> None:
    db.execute(update(Message).where(Message.status == "streaming").values(status="interrupted"))
    db.execute(update(Action).where(Action.status == "executing").values(
        status="unknown", result="Check GitHub before requesting another action."))
    db.commit()


def clear_thread(db: Session, chat: UUID) -> None:
    ensure_idle(db, chat)
    # Delete the saver rows in the same transaction as the application history.
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        db.execute(text(f"DELETE FROM {table} WHERE thread_id = :thread"), {"thread": str(chat)})
