import logging
import shutil
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from threading import Lock
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.ingestion import repository
from app.ingestion.repository import IndexFailure
from app.models.indexing import Snapshot
from app.retrieval import bm25, vector_store
from app.retrieval.embeddings import Embeddings
from app.schemas.indexing import IndexStatus
from app.services.github import GitHubService
from app.services.github_client import GitHubClient, GitHubError

# Single-process local deployment. Readers can use the old snapshot during a build.
build_lock = Lock()
reader_lock = Lock()
log = logging.getLogger(__name__)


def remove_artifacts(settings: Settings, row: Snapshot) -> None:
    bm25.load.cache_clear()
    for root in vector_store.paths(settings, row):
        if root.exists():
            shutil.rmtree(root)


def purge(service: GitHubService, project_id: UUID) -> None:
    for row in service.db.scalars(select(Snapshot).where(Snapshot.project_id == project_id)):
        remove_artifacts(service.settings, row)
        service.db.delete(row)


def recover(db: Session, settings: Settings) -> None:
    for row in db.scalars(select(Snapshot).where(~Snapshot.is_active)):
        remove_artifacts(settings, row)
        if row.status in ("pending", "indexing"):
            row.status = "failed"
            row.error_message = "Indexing was interrupted. Retry the operation."
            row.completed_at = datetime.now(UTC)
        elif row.status == "ready":
            db.delete(row)
    db.commit()


def active(db: Session, project_id: UUID) -> Snapshot | None:
    return db.scalar(select(Snapshot).where(Snapshot.project_id == project_id, Snapshot.is_active))


def status(db: Session, project_id: UUID) -> IndexStatus:
    rows = list(db.scalars(select(Snapshot).where(Snapshot.project_id == project_id)
                           .order_by(Snapshot.created_at.desc())))
    if not rows:
        return IndexStatus(status="not_indexed")
    latest = rows[0]
    current = next((row for row in rows if row.is_active), None)
    return IndexStatus(
        status=latest.status, error=latest.error_message,
        refreshing=current is not None and latest.status in ("pending", "indexing"),
        active_commit_sha=current.commit_sha if current else None,
        file_count=current.file_count if current else 0, chunk_count=current.chunk_count if current else 0,
        indexed_at=current.completed_at if current else None,
    )


def config_hash(settings: Settings) -> str:
    fields = (settings.embedding_model, settings.embedding_dimensions, settings.chunk_max_tokens, settings.chunk_overlap_lines,
              settings.max_file_size_bytes, settings.max_repository_bytes, settings.max_index_chunks)
    return sha256(f"v1:{fields}".encode()).hexdigest()


def schedule(service: GitHubService, user_id: UUID, project_id: UUID, refresh: bool) -> UUID:
    db = service.db
    service.project(user_id, project_id)
    service.lock_user(user_id)
    service.authorized_repository(user_id, project_id)
    if bool(active(db, project_id)) != refresh:
        raise GitHubError(409, "Use refresh for indexed projects and index for new projects.")
    db.execute(delete(Snapshot).where(Snapshot.project_id == project_id,
                                      Snapshot.status.in_(("failed", "unchanged"))))
    row = Snapshot(project_id=project_id, embedding_model=service.settings.embedding_model,
                   index_config_hash=config_hash(service.settings))
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise GitHubError(409, "Indexing already in progress.") from None
    return row.id


def run_job(factory: sessionmaker[Session], settings: Settings, client: GitHubClient,
            user_id: UUID, job_id: UUID) -> None:
    with build_lock, factory() as db:
        row = db.get(Snapshot, job_id)
        if row is None:
            return
        service = GitHubService(db, settings, client)
        try:
            row.status = "indexing"
            db.commit()
            slug, token = service.authorized_repository(user_id, row.project_id)
            row.commit_sha = client.head(slug, token)
            previous = active(db, row.project_id)
            db.commit()
            model = Embeddings(settings)
            unchanged = (previous is not None and previous.commit_sha == row.commit_sha
                         and previous.index_config_hash == row.index_config_hash
                         and vector_store.healthy(settings, previous, model))
            if not unchanged:
                root = vector_store.paths(settings, row)[0]
                repository.clone(root, slug, token, row.commit_sha)
                vector_store.build(settings, row, model)
                if not vector_store.healthy(settings, row, model):
                    raise IndexFailure("Index validation failed. Retry indexing.")
            db.flush()
            db.expire_all()
            slug, token = service.authorized_repository(user_id, row.project_id)
            if client.head(slug, token) != row.commit_sha:
                raise IndexFailure("Repository changed during indexing. Please retry.")
            with reader_lock:
                if previous and not unchanged:
                    from app.services.chats import invalidate
                    invalidate(db, project=row.project_id)
                    previous.is_active = False
                    db.flush()
                row.status = "unchanged" if unchanged else "ready"
                row.is_active = not unchanged
                row.completed_at = datetime.now(UTC)
                db.commit()
        except Exception as exc:
            db.rollback()
            row = db.get(Snapshot, job_id)
            if row is None or row.is_active:
                return
            log.warning("Index job %s failed (%s)", job_id, type(exc).__name__)
            row.status = "failed"
            row.completed_at = datetime.now(UTC)
            row.error_message = (str(exc) if isinstance(exc, (GitHubError, IndexFailure))
                                 else "Indexing failed. Check local storage and Gemini availability.")
            db.commit()
            remove_artifacts(settings, row)
            return
        if previous and not unchanged:
            remove_artifacts(settings, previous)
            db.delete(previous)
            db.commit()


@contextmanager
def authorized_snapshot(service: GitHubService, user_id: UUID, project_id: UUID,
                        snapshot_id: UUID | None = None):
    slug, token = service.authorized_repository(user_id, project_id)
    service.client.head(slug, token)
    with reader_lock:
        row = active(service.db, project_id)
        if snapshot_id and (row is None or row.id != snapshot_id):
            raise GitHubError(410, "The snapshot changed. Retry the investigation.")
        if row is None:
            raise GitHubError(409, "Index this repository first.")
        try:
            yield row
        except GitHubError:
            raise
        except IndexFailure as exc:
            raise GitHubError(409, str(exc)) from None
        except Exception:
            raise GitHubError(503, "Index unavailable. Refresh this project.") from None
