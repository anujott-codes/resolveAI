from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

GitHubID = Annotated[int, Field(gt=0, le=2**63 - 1)]
IssueState = Literal["open", "closed", "all"]


class OAuthStart(BaseModel):
    authorization_url: str
    state: str


class OAuthCallback(BaseModel):
    state: SecretStr = Field(min_length=1, max_length=128)
    code: SecretStr = Field(min_length=1, max_length=512)


class ConnectionStatus(BaseModel):
    connected: bool
    login: str | None = None
    expires_at: datetime | None = None


class DisconnectResult(BaseModel):
    revocation: Literal["revoked", "already_disconnected", "unconfirmed"]


class Repository(BaseModel):
    id: GitHubID
    name: str
    full_name: str
    private: bool
    language: str | None = None


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository_id: GitHubID


class ProjectIdentity(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    repository_id: GitHubID
    name: str
    full_name: str


class Issue(BaseModel):
    number: int
    title: str
    state: Literal["open", "closed"]
    html_url: str
    body: str | None = None


class IssuePage(BaseModel):
    items: list[Issue]
    has_more: bool
