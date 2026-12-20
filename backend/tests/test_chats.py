import json
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from sqlalchemy import select, text

from app.agent import graph
from app.models.github import GitHubConnection
from test_github import add_user, connect, github
from test_indexing import SOURCE, commit, project
from test_investigation import answer, call


class Model:
    def __init__(self):
        self.inputs = []
        self.calls = [call("read_source", file_path="account.py", start_line=3, end_line=5)]
        self.output = {**answer(), "edits": [], "actions": []}

    def bind_tools(self, tools):
        self.tools = [t.name for t in tools]
        return self

    def bind(self, **kwargs):
        return self

    async def ainvoke(self, messages):
        if messages[0].content.startswith("Write only"):
            return AIMessage(content="Password verification")
        self.inputs.append(json.loads(messages[1].content))
        calls, self.calls = self.calls, []
        return AIMessage(content="private reasoning", tool_calls=calls)

    async def astream(self, messages):
        data = json.dumps(self.output)
        for i in range(0, len(data), 9):
            yield AIMessageChunk(content=data[i:i+9])


@pytest.fixture
def chat(project, monkeypatch):
    client, headers, url, repo, provider, settings = project
    model = Model()
    monkeypatch.setattr(graph, "create_model", lambda _: model)
    assert client.post(url + "/index", headers=headers).status_code == 202
    base = url + "/chats"
    result = client.post(base, headers=headers)
    assert result.status_code == 201, result.text
    return client, headers, base + "/" + result.json()["id"], model


def send(chat, **data):
    client, headers, path, _ = chat
    result = client.post(path + "/messages", headers=headers, json=data)
    assert result.status_code == 200, result.text
    assert "private reasoning" not in result.text
    return [(e.splitlines()[0][7:], json.loads(e.splitlines()[1][6:]))
            for e in result.text.strip().split("\n\n") if not e.startswith(":")]


def test_conversation(chat, session):
    client, h, path, model = chat
    base, thread = path.rsplit("/", 1)
    events = send(chat, issue_number=5)
    assert events[-1][0] == "message_completed", events
    assert events[-1][1]["citations"][0]["file_path"] == "account.py"
    assert any(k == "activity" for k, _ in events)
    assert client.get(path, headers=h).json()["title"] == "Password verification"
    sql = text("SELECT count(*) FROM checkpoints WHERE thread_id=:id")
    assert session.scalar(sql, {"id": thread})
    assert send(chat, query="Why?")[-1][0] == "message_completed"
    memory = model.inputs[-1]["conversation"]
    assert memory["previous_turns"][0]["answer"] == events[-1][1]["content"]
    assert memory["current_evidence"][0]["file_path"] == "account.py"
    assert model.inputs[-1]["issue"]["number"] == 5
    assert client.patch(path, headers=h, json={"title": "Manual"}).json()["title"] == "Manual"
    assert send(chat, query="Explain", issue_number=None)[-1][0] == "message_completed"
    assert client.get(path, headers=h).json()["issue_number"] is None
    assert client.get(path, headers=h).json()["title"] == "Manual"
    rows = client.get(path + "/messages?limit=2&before=5", headers=h).json()
    assert [r["sequence"] for r in rows] == [3, 4]
    other = client.post(base, headers=h).json()["id"]
    assert client.get(base + "/" + other + "/messages", headers=h).json() == []
    assert len(client.get(base, headers=h).json()) == 2
    assert client.delete(path, headers=h).status_code == 204
    assert not session.scalar(sql, {"id": thread})
    assert client.get(path, headers=h).status_code == 404


def test_actions(chat, monkeypatch):
    client, h, path, model = chat
    writes = []
    monkeypatch.setattr(client.app.state.github_client, "issue_write",
                        lambda slug, token, number, kind, value: writes.append((slug, number, kind, value)) or "succeeded")
    model.output["actions"] = [{"kind": "comment", "value": "Checked"}, {"kind": "add_label", "value": "bug"}]
    events = send(chat, issue_number=5, query="Comment and add bug")
    assert events[-1][0] == "message_completed", events
    assert not writes
    one, two = [path + "/actions/" + a["id"] for k, a in events if k == "approval_required"]
    assert client.post(two + "/reject", headers=h).json()["status"] == "rejected"
    assert client.post(two + "/approve", headers=h).status_code == 409
    assert client.post(one + "/approve", headers=h, json={"value": "modified"}).status_code == 422
    assert not writes
    assert client.post(one + "/approve", headers=h).json()["status"] == "succeeded"
    assert client.post(one + "/approve", headers=h).status_code == 409
    assert writes == [("org/example", 5, "comment", "Checked")]


def test_ownership(chat, session, project):
    client, h, path, model = chat
    _, other = add_user(client, "another@example.org")
    assert client.get(path, headers=other).status_code == 404
    assert client.get(path + "/messages").status_code == 401
    assert client.get(path.replace(path.split("/")[2], str(UUID(int=0))), headers=h).status_code == 404
    row = session.scalar(select(GitHubConnection))
    row.github_user_id += 1
    session.commit()
    assert client.get(path, headers=h).status_code == 404
    client.delete("/github/connection", headers=h)
    assert client.get(path, headers=h).status_code == 409
    connect(client, h)
    assert client.get(path, headers=h).status_code == 200
    project[4].available = False
    assert client.get(path, headers=h).status_code == 404


def test_diffs(chat, project):
    client, h, path, model = chat
    line = SOURCE.splitlines(True)[-1]
    edit = dict(evidence_id="E1", start_line=5, end_line=5, original=line,
                replacement="        return False\n", explanation="Example")
    model.output["edits"] = [{**edit, "original": "wrong"}, edit, edit, {**edit, "evidence_id": "E9"}]
    msg = send(chat, query="Change")[-1][1]
    change, = msg["proposed_changes"]
    assert change["original"] == line and "+        return False" in change["diff"]
    assert msg["warnings"]
    assert client.get(path + "/messages", headers=h).json()[-1] == msg
    assert (project[3] / "account.py").read_text() == SOURCE


def test_refresh_invalidates_old_evidence(chat, project):
    client, h, path, model = chat
    _, _, url, repo, provider, _ = project
    model.output["actions"] = [{"kind": "remove_label", "value": "bug"}]
    events = send(chat, issue_number=5, query="Remove bug")
    first = events[-1][1]
    old = provider.sha
    (repo / "account.py").write_text("pass\n")
    provider.sha = commit(repo)
    assert client.post(url + "/refresh", headers=h).status_code == 202
    assert client.get(path + "/actions", headers=h).json()[0]["status"] == "stale"
    model.output = answer()
    follow = send(chat, query="I changed this, can you check?")[-1][1]
    assert follow["commit_sha"] != old
    assert not follow["citations"] and "verify_password" not in follow["content"]
    assert model.inputs[-1]["conversation"]["snapshot_changed"]
    assert not model.inputs[-1]["conversation"]["current_evidence"]
    assert client.get(path + "/messages", headers=h).json()[1] == first


def test_interrupt_recovery(chat, session, monkeypatch):
    from app.models.chat import Message
    from app.services.chats import recover_chats
    client, h, path, model = chat
    original = model.astream

    async def broken(*args):
        yield AIMessageChunk(content='{"passages": [')
        raise TimeoutError("private failure")
    monkeypatch.setattr(model, "astream", broken)
    assert send(chat, query="Start")[-1][0] == "error"
    assert client.get(path + "/messages", headers=h).json()[-1]["status"] == "interrupted"
    row = session.scalar(select(Message).where(Message.role == "assistant"))
    row.status = "streaming"
    session.commit()
    assert client.post(path + "/messages", headers=h, json={"query": "duplicate"}).status_code == 409
    assert client.delete(path, headers=h).status_code == 409
    recover_chats(session)
    monkeypatch.setattr(model, "astream", original)
    model.calls = [call("read_source", file_path="account.py", start_line=3, end_line=5)]
    assert send(chat, query="Retry")[-1][0] == "message_completed"
    assert not model.inputs[-1]["conversation"]["previous_turns"]


def test_rebuild_missing_checkpoint(chat, session, project):
    client, h, path, model = chat
    assert send(chat, query="First")[-1][0] == "message_completed"
    thread = path.rsplit("/", 1)[1]
    client.portal.call(client.app.state.checkpointer.adelete_thread, thread)
    second = send(chat, query="Second")
    assert second[-1][0] == "message_completed", second
    assert model.inputs[-1]["conversation"]["previous_turns"][0]["question"] == "First"
    assert client.delete(project[2], headers=h).status_code == 204
    assert not session.scalar(text("SELECT count(*) FROM checkpoints WHERE thread_id=:id"), {"id": thread})


def test_expired_and_uncertain_action(chat, session, monkeypatch):
    from app.models.chat import Action, now
    client, h, path, model = chat
    model.output["actions"] = [{"kind": "comment", "value": "Hello"}, {"kind": "remove_label", "value": "help"}]
    events = send(chat, issue_number=5, query="Propose both")
    first, second = [a["id"] for k, a in events if k == "approval_required"]
    session.get(Action, UUID(first)).expires_at = now()
    session.commit()
    assert client.post(f"{path}/actions/{first}/approve", headers=h).status_code == 409
    calls = []

    def timeout(*args):
        calls.append(1)
        raise TimeoutError
    monkeypatch.setattr(client.app.state.github_client, "issue_write", timeout)
    url = f"{path}/actions/{second}/approve"
    assert client.post(url, headers=h).json()["status"] == "unknown"
    assert client.post(url, headers=h).status_code == 409
    assert calls == [1]


def test_stream_omits_invalid_passage(chat):
    *_, model = chat
    model.output["passages"] += answer(quote="invented")["passages"]
    model.output["passages"][-1]["text"] = "Unverified"
    model.output["passages"] += answer()["passages"]
    events = send(chat, query="Explain")
    deltas = [data["text"] for k, data in events if k == "text_delta"]
    assert len(deltas) == 2 and "".join(deltas) == events[-1][1]["content"]
    assert "Unverified" not in str(events)
    assert len(events[-1][1]["citations"]) == 1


def test_new_app_restores_checkpoint(chat, project, session, monkeypatch):
    from fastapi.testclient import TestClient
    from app.core.database import get_session
    from app.main import create_app

    client, h, path, model = chat
    assert send(chat, query="Find the method")[-1][0] == "message_completed"
    app = create_app(project[-1])
    app.state.session_factory = client.app.state.session_factory
    app.dependency_overrides[get_session] = lambda: session
    # No history fallback. This turn must actually load the PostgreSQL checkpoint.
    monkeypatch.setattr("app.services.chats.history", lambda *args: pytest.fail("Checkpoint not restored"))
    with TestClient(app) as reopened:
        app.state.github_client = client.app.state.github_client
        assert send((reopened, h, path, model), query="Explain it")[-1][0] == "message_completed"
        assert model.inputs[-1]["conversation"]["previous_turns"][0]["question"] == "Find the method"


class TestConcurrent:
    @pytest.fixture
    def session(self, engine):
        # Real commits allow two independent request connections to see the same action.
        from sqlalchemy.orm import Session
        from app.models.user import User
        with Session(engine, expire_on_commit=False) as db:
            yield db
            db.rollback()
            owner = db.scalar(select(User).where(User.email == "owner@example.com"))
            if owner:
                db.delete(owner)
                db.commit()

    def test_concurrent_approval(self, chat, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        client, h, path, model = chat
        from app.core.database import get_session
        client.app.dependency_overrides.pop(get_session)
        writes = []
        model.output["actions"] = [{"kind": "add_label", "value": "help wanted"}]
        monkeypatch.setattr(client.app.state.github_client, "issue_write",
                            lambda *args: writes.append(args[-1]) or "succeeded")
        events = send(chat, issue_number=5, query="Add label")
        action = next(a for k, a in events if k == "approval_required")
        gate = Barrier(2)

        def approve(_):
            gate.wait(timeout=5)
            return client.post(path + "/actions/" + action["id"] + "/approve", headers=h).status_code

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(approve, range(2))) == [200, 409]
        assert writes == ["help wanted"]


def test_title_fallback_and_bounded_context(chat, project, monkeypatch):
    client, h, path, model = chat
    project[-1].chat_context_turns = 1
    invoke = model.ainvoke

    async def fail_title(messages):
        if messages[0].content.startswith("Write only"):
            raise RuntimeError("title provider failed")
        return await invoke(messages)
    monkeypatch.setattr(model, "ainvoke", fail_title)
    assert send(chat, query="Find account")[-1][0] == "message_completed"
    assert client.get(path, headers=h).json()["title"] == "Find account"
    assert send(chat, query="Second")[-1][0] == "message_completed"
    assert send(chat, query="Third")[-1][0] == "message_completed"
    prev = model.inputs[-1]["conversation"]["previous_turns"]
    assert len(prev) == 1 and prev[0]["question"] == "Second"


def test_label_and_comment_requests():
    import httpx
    from app.services.github_client import GitHubClient
    calls = []

    def record(req):
        calls.append((req.method, req.url.raw_path, json.loads(req.content or b"{}")))
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(record)) as http:
        api = GitHubClient(http)
        for kind in ("comment", "add_label", "remove_label"):
            assert api.issue_write("org/example", "mock", 5, kind, "needs help") == "succeeded"
    assert calls == [
        ("POST", b"/repos/org/example/issues/5/comments", {"body": "needs help"}),
        ("GET", b"/repos/org/example/labels/needs%20help", {}),
        ("POST", b"/repos/org/example/issues/5/labels", {"labels": ["needs help"]}),
        ("DELETE", b"/repos/org/example/issues/5/labels/needs%20help", {}),
    ]


def test_disconnect_invalidates_approval(chat):
    client, h, path, model = chat
    model.output["actions"] = [{"kind": "comment", "value": "Checked"}]
    assert send(chat, issue_number=5, query="Post this")[-1][0] == "message_completed"
    client.delete("/github/connection", headers=h)
    assert client.get(path + "/messages", headers=h).status_code == 409
    connect(client, h)
    assert len(client.get(path + "/messages", headers=h).json()) == 2
    assert client.get(path + "/actions", headers=h).json()[0]["status"] == "stale"


def test_cancel_stream(chat, monkeypatch):
    import asyncio
    from app.services import conversation

    client, h, path, model = chat
    original = conversation.converse
    cancelled = []

    async def stop_early(*args):
        # Simulate cancellation of the generator while a model request is running.
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.append(True)

    original_events = conversation.events

    async def disconnect(*args):
        stream = original_events(*args)
        yield await anext(stream)
        await asyncio.sleep(0.01)
        await stream.aclose()

    monkeypatch.setattr(conversation, "converse", stop_early)
    monkeypatch.setattr("app.routers.chats.events", disconnect)
    assert send(chat, query="Cancel")[0][0] == "message_started"
    assert cancelled and client.get(path + "/messages", headers=h).json()[-1]["status"] == "interrupted"
    monkeypatch.setattr(conversation, "converse", original)
    monkeypatch.setattr("app.routers.chats.events", original_events)
    assert send(chat, query="Try again")[-1][0] == "message_completed"
