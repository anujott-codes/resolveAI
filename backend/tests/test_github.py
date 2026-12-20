import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
from base64 import urlsafe_b64encode
from hashlib import sha256

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.database import get_session
from app.main import create_app
from app.mcp.github import create_github_mcp
from app.models.github import GitHubConnection, GitHubOAuthAttempt
from app.services.github_client import GitHubClient
from test_auth import ACCOUNT, bearer

TOKEN = "ghu_mock-user-token"
CODE = "mock-authorization-code"
REPO = {"id": 123, "name": "example", "full_name": "org/example", "private": True}
ISSUE = {"number": 5, "title": "An issue", "state": "open", "html_url": "https://github.com/org/example/issues/5"}
NEXT = '<https://api.github.com/ignored?page=2>; rel="next"'


class MockGitHub:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.repository = REPO
        self.available = True
        self.revoke_status = 204
        self.token_error = False
        self.repo_error: httpx.Response | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/login/oauth/access_token":
            assert request.method == "POST"
            if self.token_error:
                return httpx.Response(200, json={"error": "bad_verification_code", "error_description": CODE})
            return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 28800})
        if path == "/applications/test-app/token":
            assert request.method == "DELETE"
            assert request.headers["Authorization"].startswith("Basic ")
            return httpx.Response(self.revoke_status)
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if path == "/repos/org/example/commits/HEAD":
            return httpx.Response(200, json={"sha": self.sha})
        if path == "/user":
            return httpx.Response(200, json={"id": 44, "login": "octocat"})
        if path == "/user/installations":
            return httpx.Response(200, json={"installations": [{"id": 11}]})
        if path == "/user/installations/11/repositories":
            if self.repo_error is not None:
                return self.repo_error
            if request.url.params["page"] == "1":
                return httpx.Response(200, json={"repositories": []}, headers={"Link": NEXT})
            return httpx.Response(200, json={"repositories": [self.repository] if self.available else []})
        if path == f"/repos/{self.repository['full_name']}/issues":
            if request.url.params["page"] == "1":
                return httpx.Response(200, json=[{**ISSUE, "pull_request": {}}], headers={"Link": NEXT})
            return httpx.Response(200, json=[ISSUE])
        if path == f"/repos/{self.repository['full_name']}/issues/5":
            return httpx.Response(200, json=ISSUE)
        if path == f"/repos/{self.repository['full_name']}/issues/6":
            return httpx.Response(200, json={**ISSUE, "number": 6, "pull_request": {}})
        raise AssertionError(path)


@pytest.fixture
def github(settings: Settings, session: Session) -> Iterator[tuple[TestClient, MockGitHub, Settings]]:
    configured = Settings(
        database_url=settings.database_url, jwt_secret=settings.jwt_secret, _env_file=None,
        github_client_id="test-app", github_client_secret="test-app-secret", github_token_key=Fernet.generate_key().decode(),
    )
    app = create_app(configured)
    app.state.session_factory = sessionmaker(bind=session.get_bind(), expire_on_commit=False,
                                             join_transaction_mode="create_savepoint")
    app.dependency_overrides[get_session] = lambda: session
    provider = MockGitHub()
    with TestClient(app) as client, httpx.Client(transport=httpx.MockTransport(provider)) as http:
        app.state.github_client = GitHubClient(http)
        yield client, provider, configured


def add_user(client: TestClient, email: str = "owner@example.com") -> tuple[UUID, dict[str, str]]:
    registration = client.post("/auth/register", json={**ACCOUNT, "email": email})
    assert registration.status_code == 201
    login = client.post("/auth/login", json={**ACCOUNT, "email": email})
    return UUID(registration.json()["id"]), bearer(login.json()["access_token"])


def start(client: TestClient, headers: dict[str, str]) -> dict:
    result = client.post("/github/connect", headers=headers)
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    return result.json()


def complete(client: TestClient, headers: dict[str, str], state: str) -> httpx.Response:
    return client.post("/github/connect/complete", headers=headers, json={"state": state, "code": CODE})


def connect(client: TestClient, headers: dict[str, str]) -> None:
    result = complete(client, headers, start(client, headers)["state"])
    assert result.status_code == 200
    assert result.json()["login"] == "octocat"


def test_oauth_state_pkce_and_token_storage(github, session: Session) -> None:
    client, provider, settings = github
    owner, headers = add_user(client)
    _, stranger = add_user(client, "stranger@example.com")
    assert client.post("/github/connect").status_code == 401
    attempt = start(client, headers)
    params = parse_qs(urlsplit(attempt["authorization_url"]).query)
    assert params["redirect_uri"] == ["http://localhost:3000/github/callback"]
    assert params["state"] == [attempt["state"]]
    assert params["code_challenge_method"] == ["S256"]
    assert "scope" not in params
    assert complete(client, stranger, attempt["state"]).status_code == 400
    assert complete(client, headers, "wrong").status_code == 400
    assert not provider.requests
    assert complete(client, headers, attempt["state"]).status_code == 200
    assert complete(client, headers, attempt["state"]).status_code == 400

    exchange = parse_qs(provider.requests[0].content.decode())
    digest = sha256(exchange["code_verifier"][0].encode()).digest()
    assert params["code_challenge"] == [urlsafe_b64encode(digest).rstrip(b"=").decode()]
    assert exchange["redirect_uri"] == params["redirect_uri"]
    connection = session.get(GitHubConnection, owner)
    assert connection is not None and connection.github_user_id == 44
    assert TOKEN not in connection.encrypted_token
    assert settings.github_token_key is not None
    cipher = Fernet(settings.github_token_key.get_secret_value())
    assert cipher.decrypt(connection.encrypted_token).decode() == TOKEN
    assert TOKEN not in client.get("/github/connection", headers=headers).text
    assert not client.get("/github/connection", headers=stranger).json()["connected"]


def test_oauth_expiry_replacement_and_provider_failure(github, session: Session) -> None:
    client, provider, _ = github
    owner, headers = add_user(client)
    first = start(client, headers)
    second = start(client, headers)
    assert complete(client, headers, first["state"]).status_code == 400
    attempt = session.get(GitHubOAuthAttempt, owner)
    assert attempt is not None
    attempt.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    assert complete(client, headers, second["state"]).status_code == 400
    assert not provider.requests

    provider.token_error = True
    third = start(client, headers)
    failure = complete(client, headers, third["state"])
    assert failure.status_code == 400 and CODE not in failure.text
    assert complete(client, headers, third["state"]).status_code == 400
    assert len(provider.requests) == 1
    provider.token_error = False
    connect(client, headers)
    row = session.get(GitHubConnection, owner)
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    assert not client.get("/github/connection", headers=headers).json()["connected"]
    assert client.get("/github/repositories", headers=headers).status_code == 409


def test_projects_issues_and_disconnect(github) -> None:
    client, provider, _ = github
    _, owner = add_user(client)
    _, other = add_user(client, "other@example.com")
    connect(client, owner)
    assert client.get("/github/repositories", headers=owner).json()[0]["id"] == REPO["id"]
    assert client.get("/github/repositories", headers=other).status_code == 409

    assert client.post("/projects", headers=owner, json={"repository_id": 404}).status_code == 404
    assert client.post("/projects", headers=owner, json={"repository_id": REPO["id"], "name": "made up"}).status_code == 422
    response = client.post("/projects", headers=owner, json={"repository_id": REPO["id"]})
    assert response.status_code == 201
    project = response.json()
    assert project["name"] == REPO["name"]
    assert client.post("/projects", headers=owner, json={"repository_id": REPO["id"]}).status_code == 409
    path = f"/projects/{project['id']}"
    assert client.get("/projects", headers=other).json() == []
    assert client.delete(path, headers=other).status_code == 404
    assert client.get(f"{path}/issues", headers=other).status_code == 404

    provider.repository = {**REPO, "full_name": "org/renamed"}
    assert client.get(f"{path}/issues", headers=owner).json() == {"items": [], "has_more": True}
    issue_page = client.get(f"{path}/issues?state=all&page=2", headers=owner)
    assert issue_page.json()["items"][0]["number"] == 5
    assert provider.requests[-1].url.path == "/repos/org/renamed/issues"
    assert provider.requests[-1].url.params["state"] == "all"
    provider.available = False
    assert client.get(f"{path}/issues", headers=owner).status_code == 404

    pending = start(client, owner)
    provider.revoke_status = 500
    assert client.delete("/github/connection", headers=owner).json() == {"revocation": "unconfirmed"}
    assert not client.get("/github/connection", headers=owner).json()["connected"]
    assert complete(client, owner, pending["state"]).status_code == 400
    assert client.get("/projects", headers=owner).json() == [project]
    assert client.get(f"{path}/issues", headers=owner).status_code == 409
    assert client.delete("/github/connection", headers=owner).json() == {"revocation": "already_disconnected"}
    assert client.delete(path, headers=owner).status_code == 204
    assert client.get("/projects", headers=owner).json() == []


@pytest.mark.parametrize(("upstream", "expected"), [(401, 409), (429, 429), (500, 502)])
def test_github_errors_are_sanitized(github, upstream: int, expected: int) -> None:
    client, provider, _ = github
    _, owner = add_user(client)
    connect(client, owner)
    provider.repo_error = httpx.Response(upstream, json={"message": TOKEN})
    response = client.get("/github/repositories", headers=owner)
    assert response.status_code == expected
    assert TOKEN not in response.text


def test_mcp_tools_use_project_ownership_and_github_access(github, session: Session) -> None:
    client, provider, settings = github
    owner, headers = add_user(client)
    other, other_headers = add_user(client, "other@example.com")
    connect(client, headers)
    connect(client, other_headers)
    project = client.post("/projects", headers=headers, json={"repository_id": REPO["id"]}).json()
    project_id = project["id"]
    sessions = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    github_client = client.app.state.github_client

    async def exercise_tools() -> None:
        async with Client(create_github_mcp(owner, sessions, settings, github_client)) as mcp:
            tools = await mcp.list_tools()
            assert {tool.name for tool in tools} == {"list_issues", "get_issue"}
            assert all("user_id" not in tool.inputSchema["properties"] for tool in tools)
            page = await mcp.call_tool("list_issues", {"project_id": project_id, "page": 2})
            assert page.structured_content["items"][0]["number"] == 5
            issue = await mcp.call_tool("get_issue", {"project_id": project_id, "number": 5})
            assert issue.structured_content["title"] == ISSUE["title"]
            with pytest.raises(ToolError, match="GitHub issue not found"):
                await mcp.call_tool("get_issue", {"project_id": project_id, "number": 6})
            provider.available = False
            with pytest.raises(ToolError, match="repository is unavailable"):
                await mcp.call_tool("get_issue", {"project_id": project_id, "number": 5})

        async with Client(create_github_mcp(other, sessions, settings, github_client)) as mcp:
            with pytest.raises(ToolError, match="Project not found"):
                await mcp.call_tool("list_issues", {"project_id": project_id})

    asyncio.run(exercise_tools())
