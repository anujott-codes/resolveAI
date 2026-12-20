import json
import re
from functools import lru_cache
from pathlib import Path

from rank_bm25 import BM25Plus


def tokens(text: str) -> list[str]:
    result = []
    for word in re.findall(r"\w+", text):
        result.append(word.casefold())
        parts = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", word).split("_")
        if len(parts) > 1:
            result.extend(part.casefold() for part in parts if part)
    return result or ([text.strip()] if text.strip() else [])


@lru_cache(maxsize=4)
def load(path: Path) -> tuple[list[str], BM25Plus]:
    corpus = json.loads(path.read_text())
    return list(corpus), BM25Plus(list(corpus.values()), delta=0)


def search(path: Path, query: str, limit: int) -> list[str]:
    ids, index = load(path)
    scores = index.get_scores(tokens(query))
    return [ids[i] for i in sorted(range(len(ids)), key=lambda i: -scores[i]) if scores[i] > 0][:limit]
