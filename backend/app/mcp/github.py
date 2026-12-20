from typing import Annotated
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.schemas.github import Issue, IssuePage, IssueState
from app.services.github import GitHubService
from app.services.github_client import GitHubClient, GitHubError

PositiveInt = Annotated[int, Field(ge=1, le=2**31 - 1)]


def create_github_mcp(
    user_id: UUID, sessions: sessionmaker[Session], settings: Settings, client: GitHubClient,
) -> FastMCP:
    """Create an in-process server for an already authenticated ResolveAI user."""
    server = FastMCP("ResolveAI GitHub")

    @server.tool
    def list_issues(project_id: UUID, state: IssueState = "open", page: PositiveInt = 1) -> IssuePage:
        """List GitHub issues for a ResolveAI project, excluding pull requests."""
        with sessions() as db:
            try:
                return GitHubService(db, settings, client).issues(user_id, project_id, state, page)
            except GitHubError as exc:
                raise ToolError(exc.detail) from None

    @server.tool
    def get_issue(project_id: UUID, number: PositiveInt) -> Issue:
        """Read a GitHub issue by number for a ResolveAI project."""
        with sessions() as db:
            try:
                return GitHubService(db, settings, client).issue(user_id, project_id, number)
            except GitHubError as exc:
                raise ToolError(exc.detail) from None

    return server
