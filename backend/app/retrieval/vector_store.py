import json
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
from itertools import batched
from pathlib import Path

import chromadb
from chromadb.config import Settings as ChromaSettings

from app.core.config import Settings
from app.ingestion.chunking import chunks
from app.ingestion.repository import IndexFailure, files, git
from app.models.indexing import Snapshot
from app.retrieval import bm25
from app.retrieval.embeddings import Embeddings


def paths(settings: Settings, row: Snapshot) -> tuple[Path, Path, Path]:
    key = Path(str(row.project_id)) / str(row.id)
    return (settings.repository_storage_path / key, settings.chroma_storage_path / key,
            settings.bm25_storage_path / key)


@contextmanager
def collection(settings: Settings, row: Snapshot, create: bool = False):
    _, root, _ = paths(settings, row)
    if not create and not root.is_dir():
        raise IndexFailure("Index unavailable. Refresh this project.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    client = chromadb.PersistentClient(path=str(root), settings=ChromaSettings(anonymized_telemetry=False))
    name = f"project_{row.project_id.hex}_snapshot_{row.id.hex}"
    try:
        if create:
            yield client.create_collection(name, embedding_function=None, configuration={"hnsw": {"space": "cosine"}})
        else:
            yield client.get_collection(name, embedding_function=None)
    finally:
        client.close()


def build(settings: Settings, row: Snapshot, model: Embeddings) -> None:
    root, _, lexical = paths(settings, row)
    corpus = {}
    indexed = set()
    units = (chunk for path, source in files(root, row.commit_sha, settings)
             for chunk in chunks(path, source, settings, model))
    with collection(settings, row, create=True) as vectors:
        for batch in batched(units, 32):
            ids, metadata = [], []
            if len(corpus) + len(batch) > settings.max_index_chunks:
                raise IndexFailure("Too many chunks for the configured index limit.")
            for chunk in batch:
                indexed.add(chunk.file_path)
                data = asdict(chunk)
                data.pop("content")
                data.update(project_id=str(row.project_id), snapshot_id=str(row.id), commit_sha=row.commit_sha)
                key = sha256((json.dumps(data, sort_keys=True) + chunk.content).encode()).hexdigest()
                ids.append(key)
                metadata.append(data)
                corpus[key] = bm25.tokens(chunk.document)
            vectors.add(ids=ids, metadatas=metadata, documents=[c.content for c in batch],
                        embeddings=model.embed([c.document for c in batch]))
        if not corpus:
            raise IndexFailure("No eligible Python source files found.")
        if vectors.count() != len(corpus):
            raise IndexFailure("Incomplete vector index.")
    lexical.mkdir(parents=True, mode=0o700)
    (lexical / "tokens.json").write_text(json.dumps(corpus))
    row.file_count, row.chunk_count = len(indexed), len(corpus)
    row.embedding_dimensions = model.dimension


def healthy(settings: Settings, row: Snapshot, model: Embeddings) -> bool:
    root, _, lexical = paths(settings, row)
    if not root.is_dir() or model.dimension != row.embedding_dimensions:
        return False
    try:
        if git(root, "rev-parse", "HEAD").decode().strip() != row.commit_sha:
            return False
        # Check durable files even if the old corpus is still in the search cache.
        with collection(settings, row) as vectors:
            ids = json.loads((lexical / "tokens.json").read_text())
            if not all(isinstance(value, list) and value for value in ids.values()):
                return False
            return len(ids) == vectors.count() == row.chunk_count and set(ids) == set(vectors.get(include=[])["ids"])
    except Exception:
        return False
