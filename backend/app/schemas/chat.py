from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.investigation import Citation, InvestigationRequest


class Rename(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=100)


class ChatInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    project_id: UUID
    title: str
    issue_number: int | None
    created_at: datetime
    updated_at: datetime


class Turn(InvestigationRequest):
    """Omitting issue_number inherits the chat issue. Explicit null clears it."""


class Edit(BaseModel):
    evidence_id: str
    start_line: int
    end_line: int
    original: str = Field(min_length=1, max_length=12000)
    replacement: str = Field(max_length=12000)
    explanation: str = Field(max_length=1000)


class Change(BaseModel):
    commit_sha: str
    file_path: str
    start_line: int
    end_line: int
    original: str
    replacement: str
    explanation: str
    diff: str


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["comment", "add_label", "remove_label"]
    value: str = Field(min_length=1, max_length=8000)

    @field_validator("value")
    @classmethod
    def valid_value(cls, value, info):
        if not value.strip() or "\x00" in value:
            raise ValueError("Empty payload")
        if info.data.get("kind") != "comment" and (
            len(value) > 50 or value in (".", "..") or any(ord(c) < 32 for c in value)
        ):
            raise ValueError("Invalid label")
        return value


class ActionInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    message_id: UUID
    repository: str
    issue_number: int
    payload: Payload
    commit_sha: str
    status: str
    expires_at: datetime
    result: str | None


class MessageInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    sequence: int
    role: Literal["user", "assistant"]
    content: str
    issue_number: int | None
    commit_sha: str
    status: str
    citations: list[Citation]
    proposed_changes: list[Change]
    warnings: list[str]
    created_at: datetime
