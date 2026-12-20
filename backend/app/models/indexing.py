from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Snapshot(Base):
    __tablename__ = "repository_snapshots"
    __table_args__ = (
        Index("one_active_snapshot", "project_id", unique=True, postgresql_where=text("is_active")),
        Index("one_pending_snapshot", "project_id", unique=True,
              postgresql_where=text("status IN ('pending', 'indexing')")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    commit_sha: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="pending")
    is_active: Mapped[bool] = mapped_column(default=False)
    file_count: Mapped[int] = mapped_column(default=0)
    chunk_count: Mapped[int] = mapped_column(default=0)
    embedding_model: Mapped[str]
    embedding_dimensions: Mapped[int | None]
    index_config_hash: Mapped[str]
    error_message: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
