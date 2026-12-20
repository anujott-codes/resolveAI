from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class InvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str | None = Field(default=None, min_length=1, max_length=4000)
    issue_number: int | None = Field(default=None, strict=True, ge=1, le=2**31 - 1)

    @model_validator(mode="after")
    def require_input(self) -> "InvestigationRequest":
        if not self.query and not self.issue_number:
            raise ValueError("Provide a question or an issue.")
        return self


class Citation(BaseModel):
    id: str
    commit_sha: str
    file_path: str
    start_line: int
    end_line: int


class InvestigationResponse(BaseModel):
    status: Literal["completed", "partial", "insufficient_evidence"]
    answer: str
    commit_sha: str
    citations: list[Citation]
    warnings: list[str]
