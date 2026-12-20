from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class IndexStatus(BaseModel):
    status: Literal["not_indexed", "pending", "indexing", "ready", "failed", "unchanged"]
    active_commit_sha: str | None = None
    file_count: int = 0
    chunk_count: int = 0
    indexed_at: datetime | None = None
    refreshing: bool = False
    error: str | None = None


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=2000)
    top_k: int | None = Field(default=None, ge=1, le=50)


class Source(BaseModel):
    commit_sha: str
    file_path: str
    start_line: int
    end_line: int
    content: str


class Hit(Source):
    symbol_name: str | None
    class_name: str | None
    symbol_type: str
    rrf_score: float


class SearchResponse(BaseModel):
    commit_sha: str
    results: list[Hit]
