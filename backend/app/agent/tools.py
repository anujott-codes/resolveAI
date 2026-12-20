from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import islice
from typing import Annotated
from uuid import UUID

from fastmcp import Client
from langchain_core.tools import BaseTool, tool
from pydantic import Field
from sqlalchemy.orm import Session, sessionmaker

from app.agent.evidence import register
from app.core.config import Settings
from app.ingestion.repository import tree
from app.models.github import GitHubConnection
from app.retrieval.search import read, search
from app.retrieval.vector_store import paths
from app.schemas.github import IssueState
from app.schemas.indexing import SearchRequest, Source
from app.services.github import GitHubService
from app.services.github_client import GitHubClient, GitHubError
from app.services.indexing import authorized_snapshot


@dataclass
class Investigation:
    user_id: UUID
    project_id: UUID
    sessions: sessionmaker[Session]
    settings: Settings
    github: GitHubClient
    snapshot_id: UUID | None = None
    github_user_id: int | None = None
    evidence: dict[str, Source] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @contextmanager
    def snapshot(self):
        with self.sessions() as db:
            service = GitHubService(db, self.settings, self.github)
            with authorized_snapshot(service, self.user_id, self.project_id, self.snapshot_id) as row:
                if self.github_user_id is not None:
                    account = db.get(GitHubConnection, self.user_id)
                    if not account or account.github_user_id != self.github_user_id:
                        raise GitHubError(409, "GitHub account changed. Reopen this chat.")
                yield row

    def pin(self) -> None:
        with self.snapshot() as row:
            self.snapshot_id = row.id


async def issue_data(client: Client, project_id: UUID, name: str, **args) -> dict:
    result = await client.call_tool(name, {"project_id": str(project_id), **args})
    data = result.structured_content
    if name == "get_issue":
        return {"number": data["number"], "title": data["title"][:500], "state": data["state"],
                "body": (data.get("body") or "")[:8000]}
    return {"items": [{"number": i["number"], "title": i["title"][:200]} for i in data["items"][:30]],
            "has_more": data["has_more"]}


def investigation_tools(run: Investigation, client: Client) -> dict[str, BaseTool]:
    @tool
    def search_code(query: Annotated[str, Field(min_length=1, max_length=2000)]) -> list[dict]:
        """Search Python code by meaning or identifier. Returns exact source chunks and evidence IDs."""
        with run.snapshot() as row:
            hits = search(run.settings, row, SearchRequest(query=query, top_k=min(run.settings.retrieval_top_k, 5)))
            return [register(run.evidence, h) for h in hits.results if len(h.content) <= 2400]

    @tool
    def list_files(contains: Annotated[str, Field(max_length=256)] = "", offset: int = 0) -> list[str]:
        """List up to 50 Python file paths matching a case-insensitive substring. Offset starts at zero."""
        if offset < 0 or offset > 50000:
            raise ValueError("Invalid offset")
        with run.snapshot() as row:
            root = paths(run.settings, row)[0]
            names = (name for name, _ in tree(root, row.commit_sha, run.settings)
                     if contains.casefold() in name.casefold())
            return list(islice(names, offset, offset + 50))

    @tool
    def read_source(file_path: str, start_line: int, end_line: int) -> dict:
        """Read an exact inclusive 1-based Python source range. Use small ranges for citations."""
        if not 1 <= start_line <= end_line or end_line - start_line >= run.settings.agent_max_read_lines:
            return {"error": f"Use 1-based ranges of at most {run.settings.agent_max_read_lines} lines."}
        with run.snapshot() as row:
            src = read(run.settings, row, file_path, start_line, end_line)
            if not src:
                return {"error": "Source range unavailable. Check the path and line numbers."}
            if len(src.content) > 12000:
                return {"error": "Read a smaller range."}
            return register(run.evidence, src)

    @tool
    async def get_issue(number: int) -> dict:
        """Fetch a GitHub issue by number in this project."""
        return await issue_data(client, run.project_id, "get_issue", number=number)

    @tool
    async def list_issues(state: IssueState = "open", page: int = 1) -> dict:
        """List GitHub issue numbers and titles by state and page."""
        return await issue_data(client, run.project_id, "list_issues", state=state, page=page)

    return {t.name: t for t in (search_code, list_files, read_source, get_issue, list_issues)}
