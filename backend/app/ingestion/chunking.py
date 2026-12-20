import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass

from app.core.config import Settings
from app.retrieval.embeddings import Embeddings


@dataclass(frozen=True)
class Chunk:
    file_path: str
    start_line: int
    end_line: int
    symbol_name: str
    class_name: str
    symbol_type: str
    content: str

    @property
    def document(self) -> str:
        return f"{self.file_path} {self.symbol_name}\n{self.content}"


def lines_of(source: str) -> list[str]:
    # Python counts CR, LF and CRLF, not form feeds or Unicode line separators.
    return re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", source)[:-1]


def regions(body: list[ast.stmt], start: int, end: int, parent: str = "") -> Iterator[tuple[int, int, str, str, str]]:
    """Partition source without repeating the entire class for every method."""
    for node in body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        last = node.end_lineno or node.lineno
        if start < first:
            yield start, first - 1, parent, parent, "class" if parent else "module"
        name = f"{parent}.{node.name}" if parent else node.name
        if isinstance(node, ast.ClassDef):
            yield from regions(node.body, first, last, name)
        else:
            yield first, last, name, parent, "method" if parent else "function"
        start = last + 1
    if start <= end:
        yield start, end, parent, parent, "class" if parent else "module"


def chunks(path: str, source: str, settings: Settings, model: Embeddings) -> Iterator[Chunk]:
    lines = lines_of(source)
    try:
        tree = ast.parse(source)
        boundaries = {node.end_lineno for node in ast.walk(tree) if isinstance(node, ast.stmt)}
        units = regions(tree.body, 1, len(lines))
    except (SyntaxError, ValueError, RecursionError):
        units = [(1, len(lines), "", "", "fallback")]
        boundaries = set()

    for start, end, name, parent, kind in units:
        budget = settings.chunk_max_tokens - model.count(f"{path} {name}")
        while start <= end:
            stop = start - 1
            last_statement = None
            used = 0
            while stop < end:
                cost = model.count(lines[stop])
                if stop >= start and used + cost > budget:
                    break
                stop += 1
                used += cost
                if stop in boundaries:
                    last_statement = stop
            if stop < end and last_statement:
                stop = last_statement
            content = "".join(lines[start - 1:stop])
            # A single giant line cannot be split without losing exact range semantics.
            # Skip it rather than silently truncating its embedding.
            if content.strip() and model.count(content) <= budget:
                yield Chunk(path, start, stop, name, parent, kind, content)
            if stop == end:
                break
            overlap = min(settings.chunk_overlap_lines, (stop - start) // 2)
            start = stop + 1 - (0 if stop in boundaries else overlap)
