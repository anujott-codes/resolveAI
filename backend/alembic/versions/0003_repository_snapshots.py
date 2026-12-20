"""Track immutable project indexes and in-progress builds."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.create_table(
        "repository_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("commit_sha", sa.String()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("file_count", sa.Integer(), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("embedding_model", sa.String(), nullable=False),
        sa.Column("embedding_dimensions", sa.Integer()),
        sa.Column("index_config_hash", sa.String(), nullable=False),
        sa.Column("error_message", sa.String()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("one_active_snapshot", "repository_snapshots", ["project_id"],
                    unique=True, postgresql_where=sa.text("is_active"))
    op.create_index("one_pending_snapshot", "repository_snapshots", ["project_id"],
                    unique=True, postgresql_where=sa.text("status IN ('pending', 'indexing')"))


def downgrade() -> None:
    op.drop_table("repository_snapshots")
