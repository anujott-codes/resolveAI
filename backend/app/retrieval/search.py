from collections import defaultdict

from app.core.config import Settings
from app.ingestion.chunking import lines_of
from app.ingestion.repository import IndexFailure, files
from app.models.indexing import Snapshot
from app.retrieval import bm25
from app.retrieval.embeddings import Embeddings
from app.retrieval.vector_store import collection, paths
from app.schemas.indexing import Hit, SearchRequest, SearchResponse, Source


def fuse(dense: list[str], lexical: list[str], k: int) -> list[tuple[str, float]]:
    scores = defaultdict(float)
    for ranking in (dense, lexical):
        for rank, key in enumerate(ranking, 1):
            scores[key] += 1 / (k + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


def read(settings: Settings, row: Snapshot, path: str, start: int, end: int) -> Source | None:
    root, _, _ = paths(settings, row)
    item = next(files(root, row.commit_sha, settings, path), None)
    if not item:
        return None
    lines = lines_of(item[1])
    if not 1 <= start <= end <= len(lines):
        return None
    return Source(commit_sha=row.commit_sha, file_path=path, start_line=start, end_line=end,
                  content="".join(lines[start - 1:end]))


def search(settings: Settings, row: Snapshot, request: SearchRequest) -> SearchResponse:
    limit = request.top_k or settings.retrieval_top_k
    count = min(row.chunk_count, max(limit, settings.retrieval_candidates))
    if row.embedding_model != settings.embedding_model or row.embedding_dimensions != settings.embedding_dimensions:
        raise IndexFailure("Embedding settings changed. Refresh this project.")
    model = Embeddings(settings)
    lexical = paths(settings, row)[2] / "tokens.json"
    with collection(settings, row) as vectors:
        dense = vectors.query(query_embeddings=model.embed([request.query], query=True), n_results=count, include=[])["ids"][0]
        ranked = fuse(dense, bm25.search(lexical, request.query, count), settings.rrf_k)[:limit]
        result = vectors.get(ids=[key for key, _ in ranked], include=["metadatas", "documents"])
    matches = {key: (meta, doc) for key, meta, doc in zip(result["ids"], result["metadatas"], result["documents"])}
    hits = []
    for key, score in ranked:
        meta, doc = matches[key]
        source = read(settings, row, meta["file_path"], meta["start_line"], meta["end_line"])
        if (not source or source.content != doc or meta["snapshot_id"] != str(row.id)
                or meta["project_id"] != str(row.project_id) or meta["commit_sha"] != row.commit_sha):
            raise IndexFailure("Source and index differ. Refresh this project.")
        hits.append(Hit(**source.model_dump(), symbol_name=meta["symbol_name"] or None,
                        class_name=meta["class_name"] or None, symbol_type=meta["symbol_type"], rrf_score=score))
    return SearchResponse(commit_sha=row.commit_sha, results=hits)
