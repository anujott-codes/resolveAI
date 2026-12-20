import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select

from app.agent import graph
from app.agent.evidence import Draft, validate
from app.models.indexing import Snapshot
from app.schemas.indexing import Source
from test_github import TOKEN, add_user, github
from test_indexing import project


def call(name, **args):
    return {"name": name, "args": args, "id": name}


def answer(key="E1", quote="verify_password", kind="observation"):
    return {"passages": [{"kind": kind, "text": "Account defines verify_password.",
                          "references": [{"evidence_id": key, "quote": quote}]}]}


class Script:
    def __init__(self):
        self.steps = []
        self.draft = answer()
        self.inputs = []

    def bind_tools(self, tools):
        assert {t.name for t in tools} == {"get_issue", "list_issues", "list_files", "read_source", "search_code"}
        return self

    def with_structured_output(self, schema):
        assert schema is Draft
        return SimpleNamespace(ainvoke=self.finalize)

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        step = self.steps.pop(0) if self.steps else []
        if callable(step):
            await step()
            return AIMessage(content="")
        return AIMessage(content="private reasoning", tool_calls=step)

    async def finalize(self, messages):
        self.inputs.append(messages)
        return self.draft


@pytest.fixture
def case(project, monkeypatch):
    client, headers, url, repo, provider, settings = project
    script = Script()
    monkeypatch.setattr(graph, "create_model", lambda _: script)

    def ask(**data):
        return client.post(url + "/investigate", headers=headers, json=data)

    assert client.post(url + "/index", headers=headers).status_code == 202
    return ask, script


def test_inputs_and_access(project):
    client, headers, url, *_ = project
    endpoint = url + "/investigate"
    assert client.post(endpoint, json={"query": "test"}).status_code == 401
    for data in ({}, {"query": " "}, {"issue_number": -3}, {"issue_number": True},
                 {"query": "test", "user_id": "x"}, {"query": "a" * 4001}):
        assert client.post(endpoint, headers=headers, json=data).status_code == 422
    assert client.post(endpoint, headers=headers, json={"query": "test"}).status_code == 409
    _, other = add_user(client, "second@example.com")
    assert client.post(endpoint, headers=other, json={"query": "test"}).status_code == 404


def test_issue_and_iterative_search(case, project):
    ask, script = case
    client, headers, url, _, provider, _ = project
    script.steps = [[call("search_code", query="verify_password")], [
        call("read_source", file_path="account.py", start_line=4, end_line=5)]]
    response = ask(issue_number=5, query="Explain password verification")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["status"] == "completed" and result["answer"].endswith("[1]")
    assert "private reasoning" not in response.text
    assert "An issue" in str(script.inputs[0]) and "Explain password" in str(script.inputs[0])
    assert TOKEN not in str(script.inputs) and "mock-key" not in str(script.inputs)
    assert len(script.inputs) == 4
    assert "return value" in script.inputs[2][-1].content
    citation, = result["citations"]
    assert citation.pop("id") == "1"
    assert citation["commit_sha"] == provider.sha
    source = client.get(url + "/source", headers=headers, params=citation).json()
    assert "verify_password" in source["content"]


def test_issue_tools_and_listing(case):
    ask, script = case
    script.steps = [[call("list_files"), call("list_issues", page=2), call("get_issue", number=5)]]
    script.draft = {"passages": [{"kind": "question", "text": "Which path failed?", "references": []}]}
    result = ask(issue_number=5).json()
    assert result["status"] == "insufficient_evidence" and not result["citations"]
    files, issues, issue = [m.content for m in script.inputs[1] if isinstance(m, ToolMessage)]
    assert "account.py" in files and "link.py" not in files
    assert "An issue" in issues and "An issue" in issue
    assert ask(issue_number=6).status_code == 502


def test_limits_and_recovery(case, project):
    ask, script = case
    settings = project[-1]
    settings.agent_max_tool_calls = 5
    script.steps = [[call("read_source", file_path="../account.py", start_line=1, end_line=3),
                     call("read_source", file_path="account.py", start_line=1, end_line=200),
                     call("unknown_tool"), call("unknown_tool"),
                     call("read_source", file_path="account.py", start_line=4, end_line=5),
                     call("get_issue", number=5)]]
    result = ask(query="Investigate").json()
    assert result["status"] == "partial" and result["citations"]
    assert len(script.inputs) == 2 and "An issue" not in str(script.inputs)
    assert "Already requested" in str(script.inputs[-1])
    settings.agent_max_iterations = 1
    script.steps = [[call("list_files")], [call("list_files")]]
    assert ask(query="Investigate").json()["status"] == "insufficient_evidence"
    assert len(script.steps) == 1


def test_missing_key_access_and_provider_failures(case, project):
    ask, script = case
    provider, settings = project[-2:]
    provider.available = False
    assert ask(query="test").status_code == 404
    provider.available = True
    script.draft = {}
    assert ask(query="test").status_code == 503

    async def fail():
        raise RuntimeError(TOKEN)
    script.steps = [fail]
    response = ask(query="test")
    assert response.status_code == 503 and TOKEN not in response.text
    settings.gemini_api_key = None
    assert ask(query="test").status_code == 503


def test_timeout(case, project):
    ask, script = case
    project[-1].agent_timeout_seconds = 1
    script.steps = [lambda: asyncio.sleep(10)]
    assert ask(query="test").status_code == 504


def test_snapshot_retirement(case, session):
    ask, script = case

    async def retire():
        row = session.scalar(select(Snapshot).where(Snapshot.is_active))
        row.is_active = False
        session.flush()

    script.steps = [[call("read_source", file_path="account.py", start_line=4, end_line=5)], retire]
    assert ask(query="test").status_code == 410


def test_citation_integrity(case, project, session):
    settings = project[-1]
    row = session.scalar(select(Snapshot).where(Snapshot.is_active))
    src = Source(commit_sha=row.commit_sha, file_path="account.py", start_line=4, end_line=4,
                 content="    async def verify_password(value):\n")
    for change, draft in [({}, answer("E99")), ({}, answer(quote="not in file")),
                          ({"commit_sha": "0" * 40}, answer()), ({"end_line": 99}, answer()),
                          ({"content": "verify_password forged"}, answer())]:
        result = validate(settings, row, {"E1": src.model_copy(update=change)}, Draft.model_validate(draft), [])
        assert not result.citations and "Account defines" not in result.answer
    result = validate(settings, row, {"E1": src}, Draft.model_validate(answer(kind="hypothesis")), [])
    assert result.answer.startswith("Possible explanation") and result.citations


def test_empty_search_and_invalid_claim(case, monkeypatch):
    ask, script = case
    monkeypatch.setattr("app.agent.tools.search", lambda *args: SimpleNamespace(results=[]))
    script.steps = [[call("search_code", query="missing")]]
    result = ask(query="Explain missing").json()
    assert result["status"] == "insufficient_evidence"
    assert not result["citations"] and "Account defines" not in result["answer"]


def test_recovery_after_model_failure(case):
    ask, script = case

    async def fail():
        raise RuntimeError(TOKEN)

    script.steps = [[call("read_source", file_path="account.py", start_line=4, end_line=5)], fail]
    result = ask(query="Explain verification").json()
    assert result["status"] == "partial" and result["citations"]
    assert TOKEN not in str(result)


def test_revoked_access_during_investigation(case, project):
    ask, script = case

    async def revoke():
        project[-2].available = False

    script.steps = [[call("read_source", file_path="account.py", start_line=4, end_line=5)], revoke]
    response = ask(query="Explain verification")
    assert response.status_code == 404 and "verify_password" not in response.text
