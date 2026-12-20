from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, ForeignKey, Index, TIMESTAMP, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def now() -> datetime:
    return datetime.now(UTC)


class Chat(Base):
    __tablename__ = "chats"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    github_user_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(default="New chat")
    title_source: Mapped[str] = mapped_column(default="pending")
    issue_number: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), default=now)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("chat_id", "sequence"),
        Index("one_stream_per_chat", "chat_id", unique=True, postgresql_where=text("status = 'streaming'")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    chat_id: Mapped[UUID] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    sequence: Mapped[int]
    role: Mapped[str]
    content: Mapped[str] = mapped_column(default="")
    issue_number: Mapped[int | None]
    commit_sha: Mapped[str]
    status: Mapped[str]
    citations: Mapped[list] = mapped_column(JSONB, default=list)
    proposed_changes: Mapped[list] = mapped_column(JSONB, default=list)
    warnings: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), default=now)


class Action(Base):
    __tablename__ = "pending_actions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    chat_id: Mapped[UUID] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    repository_id: Mapped[int] = mapped_column(BigInteger)
    repository: Mapped[str]
    issue_number: Mapped[int]
    payload: Mapped[dict] = mapped_column(JSONB)
    commit_sha: Mapped[str]
    status: Mapped[str] = mapped_column(default="pending")
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    result: Mapped[str | None]
