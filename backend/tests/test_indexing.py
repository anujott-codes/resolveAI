import subprocess
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ingestion import repository
from app.ingestion.chunking import chunks, lines_of
from app.ingestion.filtering import decode_source, eligible
from app.models.indexing import Snapshot
from app.retrieval import bm25
from app.retrieval.embeddings import Embeddings
from app.retrieval.search import fuse
from app.retrieval.vector_store import paths
from app.services import indexing
from test_github import TOKEN, add_user, connect, github

SOURCE = "@cache\nclass Account:\n    @staticmethod\n    async def verify_password(value):\n        return value == 'correct'\n"


def test_chunks(settings):
    model = Embeddings(settings.model_copy(update={"gemini_api_key": SecretStr("fixture")}))
    source = SOURCE.replace("\n", "\r\n")
    cls, method = chunks("account.py", source, settings, model)
    assert (cls.start_line, cls.end_line, cls.symbol_name) == (1, 2, "Account")
    assert (method.start_line, method.end_line, method.symbol_name) == (3, 5, "Account.verify_password")
    assert method.content == "".join(lines_of(source)[2:])
    assert cls.content + method.content == source
    long_line = "a = " + "1 + " * 300 + "0\nnext_value = 42\n"
    remaining = list(chunks("long.py", long_line, settings, model))
    assert [part.start_line for part in remaining] == [2]
    for prefix in ("def invalid(:\n", "def valid():\n"):
        text = prefix + "    value = 1\n" * 100
        parts = list(chunks("test.py", text, settings.model_copy(update={"chunk_max_tokens": 16}), model))
        assert len(parts) > 1
        assert parts[0].start_line == 1 and parts[-1].end_line == 101
        for part in parts:
            assert part.content == "".join(lines_of(text)[part.start_line - 1:part.end_line])
            assert model.count(part.document) <= 16


def test_filtering_and_ranking():
    assert eligible("tests/test_app.py")
    for path in ("/a.py", "foo/../a.py", "build/lib.py", "vendor/a.py", "app.js", ".venv/test.py"):
        assert not eligible(path)
    assert decode_source(b"\x00") is None
    assert decode_source(b"# coding: latin-1\n# \xe9") == "# coding: latin-1\n# é"
    assert {"verify", "password", "verify_password", "error"} <= set(bm25.tokens("verify_password ValueError"))
    assert fuse(["a", "b"], ["b", "c"], 60)[0] == ("b", 1 / 62 + 1 / 61)
    assert fuse(["a"], ["b"], 60)[0][0] == "a"


def test_git_credentials(monkeypatch, tmp_path):
    def capture(args, **kwargs):
        assert TOKEN not in str(args)
        assert "Authorization: Basic " in kwargs["env"]["GIT_CONFIG_VALUE_0"]
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == "https"
        assert "core.hooksPath=/dev/null" in args
        raise subprocess.CalledProcessError(1, args, stderr=TOKEN)
    monkeypatch.setattr(subprocess, "run", capture)
    with pytest.raises(repository.IndexFailure) as exc:
        repository.git(tmp_path, "clone", token=TOKEN)
    assert TOKEN not in str(exc.value)


def commit(root: Path) -> str:
    def run(*args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=root).decode().strip()
    run("init", "-q")
    run("add", ".")
    run("-c", "user.name=fixture", "-c", "user.email=fixture@example.com", "commit", "-qm", "fixture")
    return run("rev-parse", "HEAD")


@pytest.fixture
def project(github, tmp_path, monkeypatch):
    client, provider, settings = github
    for key in ("repository_storage_path", "bm25_storage_path", "chroma_storage_path"):
        setattr(settings, key, tmp_path / key)
    repo = tmp_path / "fixture"
    repo.mkdir()
    (repo / "account.py").write_text(SOURCE)
    (repo / "link.py").symlink_to("account.py")
    (repo / "other.py").write_text("def add_numbers(x, y):\n    return x + y\n")
    provider.sha = commit(repo)
    git = repository.git

    def local(root, *args, token=None):
        if args[0] == "clone":
            assert args[-2] == "https://github.com/org/example.git" and token == TOKEN
            subprocess.run(["git", "clone", "--bare", "--template=", str(repo), "."], cwd=root, check=True)
            return b""
        return git(root, *args)

    monkeypatch.setattr(repository, "git", local)
    settings.gemini_api_key = SecretStr("mock-key")
    provider.prompts = []

    def gemini(url, *, headers, json, timeout):
        assert url == "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2:batchEmbedContents"
        assert headers["x-goog-api-key"] == "mock-key"
        vectors = []
        for item in json["requests"]:
            assert item["model"] == "models/gemini-embedding-2"
            assert item["outputDimensionality"] == settings.embedding_dimensions
            prompt = item["content"]["parts"][0]["text"]
            provider.prompts.append(prompt)
            values = [0.0] * settings.embedding_dimensions
            values[0 if "password" in prompt else 1] = 1.0
            vectors.append({"values": values})
        return httpx.Response(200, json={"embeddings": vectors})

    monkeypatch.setattr(httpx, "post", gemini)
    _, headers = add_user(client)
    connect(client, headers)
    pid = client.post("/projects", headers=headers, json={"repository_id": 123}).json()["id"]
    return client, headers, f"/projects/{pid}", repo, provider, settings


def test_index_search_refresh_and_disconnect(project, session: Session):
    client, headers, url, repo, provider, settings = project

    def status():
        return client.get(url + "/index/status", headers=headers).json()

    def search():
        return client.post(url + "/search", headers=headers, json={"query": "verify_password", "top_k": 1})

    assert status()["status"] == "not_indexed"
    assert search().status_code == 409
    assert client.post(url + "/index", headers=headers).status_code == 202
    assert status()["status"] == "ready", status()
    assert status()["file_count"] == 2
    assert client.post(url + "/index", headers=headers).status_code == 409
    assert client.get(url + "/index/status").status_code == 401
    _, other = add_user(client, "other@example.com")
    assert client.get(url + "/index/status", headers=other).status_code == 404
    assert client.post(url + "/search", headers=other, json={"query": "test"}).status_code == 404
    bm25.load.cache_clear()
    result = search()
    assert result.status_code == 200, result.text
    hit = result.json()["results"][0]
    assert any(text.startswith("title: account.py Account.verify_password | text: ") for text in provider.prompts)
    assert provider.prompts[-1] == "task: code retrieval | query: verify_password"
    assert hit["symbol_name"] == "Account.verify_password"
    question = client.post(url + "/search", headers=headers, json={"query": "Where do we check a password?"})
    assert question.json()["results"][0]["symbol_name"] == "Account.verify_password"
    assert client.post(url + "/search", headers=headers, json={"query": "  "}).status_code == 422
    params = {key: hit[key] for key in ("file_path", "start_line", "end_line", "commit_sha")}
    assert client.get(url + "/source", headers=headers, params=params).json()["content"] == hit["content"]
    for invalid in ("../account.py", "link.py", "/account.py"):
        assert client.get(url + "/source", headers=headers, params={**params, "file_path": invalid}).status_code == 404
    provider.available = False
    assert search().status_code == 404
    provider.available = True
    assert client.post(url + "/refresh", headers=headers).status_code == 202
    assert status()["status"] == "unchanged"
    current = session.scalar(select(Snapshot).where(Snapshot.is_active))
    folders = paths(settings, current)
    (folders[2] / "tokens.json").unlink()
    client.post(url + "/refresh", headers=headers)
    assert status()["status"] == "ready"
    assert not any(folder.exists() for folder in folders)
    provider.sha = "0" * 40
    client.post(url + "/refresh", headers=headers)
    assert status()["status"] == "failed" and status()["active_commit_sha"] == hit["commit_sha"]
    assert search().status_code == 200
    (repo / "account.py").unlink()
    (repo / "other.py").write_text("def multiply(x, y):\n    return x * y\n")
    provider.sha = commit(repo)
    client.post(url + "/refresh", headers=headers)
    assert status()["active_commit_sha"] == provider.sha
    assert client.get(url + "/source", headers=headers, params=params).status_code == 410
    assert search().json()["results"][0]["file_path"] == "other.py"
    row = session.scalar(select(Snapshot).where(Snapshot.is_active))
    roots = paths(settings, row)
    assert all(root.exists() for root in roots)
    assert client.delete("/github/connection", headers=headers).status_code == 200
    assert not any(root.exists() for root in roots)
    assert status()["status"] == "not_indexed"
    assert search().status_code == 409


def test_interrupted_job_and_delete(project, session):
    client, headers, url, _, _, settings = project
    pid = UUID(url.split("/")[-1])
    session.add(Snapshot(project_id=pid, embedding_model=settings.embedding_model, index_config_hash="old"))
    session.commit()
    assert client.post(url + "/index", headers=headers).status_code == 409
    indexing.recover(session, settings)
    assert indexing.status(session, pid).status == "failed"
    client.post(url + "/index", headers=headers)
    row = indexing.active(session, pid)
    roots = paths(settings, row)
    assert client.delete(url, headers=headers).status_code == 204
    assert not any(root.exists() for root in roots)


def test_same_repository_isolated_between_users(project):
    client, owner, url, _, _, _ = project
    client.post(url + "/index", headers=owner)
    _, second = add_user(client, "second@example.org")
    connect(client, second)
    second_url = "/projects/" + client.post("/projects", headers=second, json={"repository_id": 123}).json()["id"]
    client.post(second_url + "/index", headers=second)
    assert client.post(url + "/search", headers=second, json={"query": "password"}).status_code == 404
    client.delete("/github/connection", headers=owner)
    assert client.post(second_url + "/search", headers=second, json={"query": "password"}).status_code == 200


def test_embedding_change_requires_refresh(project):
    client, headers, url, _, provider, settings = project
    client.post(url + "/index", headers=headers)
    settings.embedding_dimensions = 1536
    count = len(provider.prompts)
    assert client.post(url + "/search", headers=headers, json={"query": "password"}).status_code == 409
    assert len(provider.prompts) == count
    client.post(url + "/refresh", headers=headers)
    assert client.post(url + "/search", headers=headers, json={"query": "password"}).status_code == 200


def test_missing_gemini_key(project):
    client, headers, url, _, provider, settings = project
    settings.gemini_api_key = None
    client.post(url + "/index", headers=headers)
    status = client.get(url + "/index/status", headers=headers).json()
    assert status["status"] == "failed" and "GEMINI_API_KEY" in status["error"]
    assert not provider.prompts


@pytest.mark.parametrize("status,payload", [
    (403, {"error": "mock-secret"}), (429, {}), (503, {}), (200, {}),
    (200, {"embeddings": []}), (200, {"embeddings": [{"values": [0.1]}]}),
])
def test_gemini_failures(settings, monkeypatch, status, payload):
    model = Embeddings(settings.model_copy(update={"gemini_api_key": SecretStr("mock-secret")}))
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: httpx.Response(status, json=payload))
    with pytest.raises(repository.IndexFailure) as error:
        model.embed(["file.py\nprivate source"])
    assert "mock-secret" not in str(error.value) and "private source" not in str(error.value)
