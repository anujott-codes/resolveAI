from collections.abc import Iterator
from urllib.parse import quote, urlencode

import httpx
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from app.schemas.github import GitHubID, Issue, IssuePage, IssueState, Repository

API_URL = "https://api.github.com"
TOKEN_URL = "https://github.com/login/oauth/access_token"
AUTHORIZE_URL = "https://github.com/login/oauth/authorize"


class GitHubError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class GitHubToken(BaseModel):
    access_token: str = Field(min_length=1, repr=False)
    expires_in: int = Field(gt=0, le=28800)


class GitHubUser(BaseModel):
    id: GitHubID
    login: str


class Installation(BaseModel):
    id: GitHubID


class Installations(BaseModel):
    installations: list[Installation]


class Repositories(BaseModel):
    repositories: list[Repository]


class ProviderIssue(Issue):
    pull_request: dict | None = None


def parse_response[T](response: httpx.Response, model: type[T]) -> T:
    try:
        return TypeAdapter(model).validate_json(response.content)
    except ValidationError:
        raise GitHubError(502, "GitHub returned an unexpected response.") from None


class GitHubClient:
    def __init__(self, http: httpx.Client) -> None:
        self.http = http

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            return self.http.request(
                method, url, follow_redirects=False,
                headers={"Accept": "application/json", "X-GitHub-Api-Version": "2026-03-10", **kwargs.pop("headers", {})},
                **kwargs,
            )
        except httpx.RequestError:
            raise GitHubError(502, "Couldn’t reach GitHub. Try again.") from None

    @staticmethod
    def authorization_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
        params = urlencode({
            "client_id": client_id, "redirect_uri": redirect_uri, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        return f"{AUTHORIZE_URL}?{params}"

    def exchange(self, client_id: str, secret: str, redirect_uri: str, code: str, verifier: str) -> GitHubToken:
        response = self.request("POST", TOKEN_URL, data={
            "client_id": client_id, "client_secret": secret, "redirect_uri": redirect_uri,
            "code": code, "code_verifier": verifier,
        })
        if response.is_success:
            # GitHub can send an OAuth error in a successful HTTP response.
            try:
                payload = response.json()
            except ValueError:
                raise GitHubError(502, "GitHub returned an unexpected response.") from None
            if isinstance(payload, dict) and "error" in payload:
                raise GitHubError(400, "GitHub authorization failed. Start again.")
            return parse_response(response, GitHubToken)
        if response.status_code == 429:
            raise GitHubError(429, "GitHub’s rate limit was reached. Try again later.")
        raise GitHubError(502, "GitHub couldn’t complete authorization. Start again.")

    def revoke(self, client_id: str, secret: str, token: str) -> bool:
        response = self.request("DELETE", f"{API_URL}/applications/{client_id}/token",
                                auth=(client_id, secret), json={"access_token": token})
        return response.status_code in (204, 404)

    def get(self, path: str, token: str, **params: int | str) -> httpx.Response:
        response = self.request("GET", f"{API_URL}{path}", params=params, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        })
        if response.is_success:
            return response
        if response.status_code == 401:
            raise GitHubError(409, "Reconnect GitHub to continue.")
        if response.status_code == 429 or (
            response.status_code == 403 and (
                response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers
            )
        ):
            raise GitHubError(429, "GitHub’s rate limit was reached. Try again later.")
        if response.status_code in (403, 404, 410, 451):
            raise GitHubError(404, "The GitHub resource is unavailable or access has changed.")
        raise GitHubError(502, "GitHub couldn’t complete the request. Try again.")

    def user(self, token: str) -> GitHubUser:
        return parse_response(self.get("/user", token), GitHubUser)

    def repositories(self, token: str, repository_id: int | None = None) -> Iterator[Repository]:
        installation_page = 1
        while True:
            response = self.get("/user/installations", token, page=installation_page, per_page=100)
            for installation in parse_response(response, Installations).installations:
                repo_page = 1
                while True:
                    repos = self.get(f"/user/installations/{installation.id}/repositories",
                                     token, page=repo_page, per_page=100)
                    for repository in parse_response(repos, Repositories).repositories:
                        if repository_id is None or repository.id == repository_id:
                            yield repository
                    if "next" not in repos.links:
                        break
                    repo_page += 1
            if "next" not in response.links:
                break
            installation_page += 1

    def issues(self, slug: str, token: str, state: IssueState, page: int) -> IssuePage:
        response = self.get(f"/repos/{slug}/issues", token, state=state, page=page, per_page=30)
        issues = parse_response(response, list[ProviderIssue])
        return IssuePage(items=[issue for issue in issues if issue.pull_request is None],
                         has_more="next" in response.links)

    def issue(self, slug: str, token: str, number: int) -> Issue:
        issue = parse_response(self.get(f"/repos/{slug}/issues/{number}", token), ProviderIssue)
        if issue.pull_request is not None:
            raise GitHubError(404, "GitHub issue not found.")
        return issue

    def head(self, slug: str, token: str) -> str:
        response = self.get(f"/repos/{slug}/commits/HEAD", token)
        return parse_response(response, RepositoryHead).sha

    def issue_write(self, slug: str, token: str, number: int, kind: str, value: str) -> str:
        path = f"/repos/{slug}/issues/{number}"
        method = "POST"
        options = {}
        if kind == "comment":
            path += "/comments"
            options["json"] = {"body": value}
        elif kind == "add_label":
            try:
                self.get(f"/repos/{slug}/labels/{quote(value, safe='')}", token)
            except GitHubError:
                return "failed"
            path += "/labels"
            options["json"] = {"labels": [value]}
        elif kind == "remove_label":
            method = "DELETE"
            path += "/labels/" + quote(value, safe="")
        else:
            raise GitHubError(422, "Unsupported action.")
        response = self.request(method, API_URL + path, headers={"Authorization": f"Bearer {token}"}, **options)
        if response.is_success:
            return "succeeded"
        return "unknown" if response.status_code >= 500 or response.status_code == 408 else "failed"


class RepositoryHead(BaseModel):
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
