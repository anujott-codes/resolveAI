import re
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from psycopg.errors import UniqueViolation
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.github import PROJECT_UNIQUE_CONSTRAINT, GitHubConnection, GitHubOAuthAttempt, Project
from app.models.user import User
from app.schemas.github import ConnectionStatus, DisconnectResult, Issue, IssuePage, IssueState, OAuthStart, Repository
from app.services.github_client import GitHubClient, GitHubError

REPOSITORY_SLUG = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


class GitHubService:
    def __init__(self, db: Session, settings: Settings, client: GitHubClient) -> None:
        self.db = db
        self.settings = settings
        self.client = client

    def credentials(self) -> tuple[str, str, Fernet]:
        client_id = self.settings.github_client_id
        secret = self.settings.github_client_secret
        key = self.settings.github_token_key
        if not (client_id and secret and key):
            raise GitHubError(503, "GitHub integration is not configured.")
        return client_id, secret.get_secret_value(), Fernet(key.get_secret_value())

    @property
    def redirect_uri(self) -> str:
        return f"{self.settings.frontend_origin.rstrip('/')}/github/callback"

    def lock_user(self, user_id: UUID) -> None:
        # Serialize OAuth state changes even before this user has a connection row.
        self.db.execute(select(User.id).where(User.id == user_id).with_for_update())

    def status(self, user_id: UUID) -> ConnectionStatus:
        self.credentials()
        row = self.db.get(GitHubConnection, user_id)
        if row is None or row.expires_at <= datetime.now(UTC):
            return ConnectionStatus(connected=False)
        return ConnectionStatus(connected=True, login=row.login, expires_at=row.expires_at)

    def start(self, user_id: UUID) -> OAuthStart:
        client_id, _, cipher = self.credentials()
        state, verifier = token_urlsafe(32), token_urlsafe(48)
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.lock_user(user_id)
        self.db.merge(GitHubOAuthAttempt(
            user_id=user_id,
            state_hash=sha256(state.encode()).hexdigest(),
            encrypted_verifier=cipher.encrypt(verifier.encode()).decode(),
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
            consumed=False,
        ))
        self.db.commit()
        return OAuthStart(state=state, authorization_url=self.client.authorization_url(
            client_id, self.redirect_uri, state, challenge,
        ))

    @staticmethod
    def decrypt(cipher: Fernet, encrypted: str) -> str:
        try:
            return cipher.decrypt(encrypted.encode()).decode()
        except InvalidToken:
            raise GitHubError(409, "Reconnect GitHub to continue.") from None

    def complete(self, user_id: UUID, state: str, code: str) -> ConnectionStatus:
        client_id, secret, cipher = self.credentials()
        state_hash = sha256(state.encode()).hexdigest()
        self.lock_user(user_id)
        attempt = self.db.get(GitHubOAuthAttempt, user_id)
        if (attempt is None or attempt.consumed or attempt.expires_at <= datetime.now(UTC)
                or not compare_digest(attempt.state_hash, state_hash)):
            raise GitHubError(400, "GitHub authorization expired or is invalid. Start again.")
        verifier = self.decrypt(cipher, attempt.encrypted_verifier)
        attempt.consumed = True
        self.db.commit()

        token = self.client.exchange(client_id, secret, self.redirect_uri, code, verifier)
        expires_at = datetime.now(UTC) + timedelta(seconds=token.expires_in)
        try:
            account = self.client.user(token.access_token)
        except GitHubError:
            self.revoke(client_id, secret, token.access_token)
            raise

        self.lock_user(user_id)
        current = self.db.get(GitHubOAuthAttempt, user_id, populate_existing=True)
        if current is None or current.state_hash != state_hash:
            self.db.rollback()
            self.revoke(client_id, secret, token.access_token)
            raise GitHubError(400, "GitHub authorization was canceled or replaced. Start again.")

        previous = self.db.get(GitHubConnection, user_id)
        if previous:
            from app.services.chats import invalidate
            invalidate(self.db, user=user_id)
        previous_token = previous.encrypted_token if previous else None
        self.db.merge(GitHubConnection(
            user_id=user_id, github_user_id=account.id, login=account.login,
            encrypted_token=cipher.encrypt(token.access_token.encode()).decode(), expires_at=expires_at,
        ))
        self.db.delete(current)
        self.db.commit()
        if previous_token:
            self.revoke_encrypted(client_id, secret, cipher, previous_token, except_token=token.access_token)
        return ConnectionStatus(connected=True, login=account.login, expires_at=expires_at)

    def revoke(self, client_id: str, secret: str, token: str) -> bool:
        try:
            return self.client.revoke(client_id, secret, token)
        except GitHubError:
            return False

    def revoke_encrypted(
        self, client_id: str, secret: str, cipher: Fernet, encrypted: str, *, except_token: str | None = None,
    ) -> bool:
        try:
            token = self.decrypt(cipher, encrypted)
        except GitHubError:
            return False
        return token == except_token or self.revoke(client_id, secret, token)

    def disconnect(self, user_id: UUID) -> DisconnectResult:
        client_id, secret, cipher = self.credentials()
        self.lock_user(user_id)
        attempt = self.db.get(GitHubOAuthAttempt, user_id)
        row = self.db.get(GitHubConnection, user_id)
        if attempt:
            self.db.delete(attempt)
        if row:
            self.db.delete(row)
        self.db.commit()
        if row is None:
            return DisconnectResult(revocation="already_disconnected")
        revoked = self.revoke_encrypted(client_id, secret, cipher, row.encrypted_token)
        return DisconnectResult(revocation="revoked" if revoked else "unconfirmed")

    def token(self, user_id: UUID) -> str:
        _, _, cipher = self.credentials()
        row = self.db.get(GitHubConnection, user_id)
        if row is None or row.expires_at <= datetime.now(UTC):
            raise GitHubError(409, "Connect GitHub to continue.")
        return self.decrypt(cipher, row.encrypted_token)

    def repositories(self, user_id: UUID) -> list[Repository]:
        repositories = {repo.id: repo for repo in self.client.repositories(self.token(user_id))}
        return sorted(repositories.values(), key=lambda repo: repo.full_name.casefold())

    def repository(self, token: str, repository_id: int) -> Repository:
        repository = next(self.client.repositories(token, repository_id), None)
        if repository is None:
            raise GitHubError(404, "This repository is unavailable through your GitHub connection.")
        return repository

    def projects(self, user_id: UUID) -> list[Project]:
        return list(self.db.scalars(
            select(Project).where(Project.user_id == user_id).order_by(Project.full_name, Project.id)
        ))

    def project(self, user_id: UUID, project_id: UUID) -> Project:
        project = self.db.scalar(select(Project).where(Project.id == project_id, Project.user_id == user_id))
        if project is None:
            raise GitHubError(404, "Project not found.")
        return project

    def create_project(self, user_id: UUID, repository_id: int) -> Project:
        repository = self.repository(self.token(user_id), repository_id)
        project = Project(user_id=user_id, repository_id=repository.id,
                          name=repository.name, full_name=repository.full_name)
        self.db.add(project)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            if isinstance(exc.orig, UniqueViolation) and exc.orig.diag.constraint_name == PROJECT_UNIQUE_CONSTRAINT:
                raise GitHubError(409, "You already have a project for this repository.") from None
            raise
        return project

    def delete_project(self, user_id: UUID, project_id: UUID) -> None:
        from app.models.chat import Chat
        from app.services.chats import clear_thread
        project = self.project(user_id, project_id)
        for chat in self.db.scalars(select(Chat.id).where(Chat.project_id == project.id).with_for_update()):
            clear_thread(self.db, chat)
        from app.services.indexing import purge
        purge(self, project_id)
        self.db.flush()
        self.db.delete(project)
        self.db.commit()

    def authorized_repository(self, user_id: UUID, project_id: UUID) -> tuple[str, str]:
        project = self.project(user_id, project_id)
        token = self.token(user_id)
        slug = self.repository(token, project.repository_id).full_name
        if not REPOSITORY_SLUG.fullmatch(slug) or slug.rsplit("/", 1)[1] in (".", ".."):
            raise GitHubError(502, "GitHub returned an invalid repository name.")
        return slug, token

    def issues(self, user_id: UUID, project_id: UUID, state: IssueState, page: int) -> IssuePage:
        slug, token = self.authorized_repository(user_id, project_id)
        return self.client.issues(slug, token, state, page)

    def issue(self, user_id: UUID, project_id: UUID, number: int) -> Issue:
        slug, token = self.authorized_repository(user_id, project_id)
        return self.client.issue(slug, token, number)
