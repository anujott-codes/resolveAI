from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.core.config import Settings
from app.models.indexing import Snapshot
from app.retrieval.search import read
from app.schemas.indexing import Source
from app.schemas.investigation import Citation, InvestigationResponse


class Reference(BaseModel):
    evidence_id: str
    quote: str = Field(min_length=1, description="Exact supporting substring copied from the source content.")


class Passage(BaseModel):
    kind: Literal["observation", "hypothesis", "suggestion", "question"]
    text: str = Field(min_length=1)
    references: list[Reference]


class Draft(BaseModel):
    passages: list[Passage]

    # Keep array bounds local. Gemini expands nested maxItems into an oversized grammar.
    @model_validator(mode="after")
    def bound_output(self) -> "Draft":
        if not 1 <= len(self.passages) <= 24 or any(len(p.references) > 8 for p in self.passages):
            raise ValueError("Answer exceeds passage or citation limits")
        return self


def register(evidence: dict[str, Source], source: Source) -> dict:
    key = f"E{len(evidence) + 1}"
    evidence[key] = source
    return {"evidence_id": key, **source.model_dump()}


def validate(settings: Settings, row: Snapshot, evidence: dict[str, Source],
             draft: Draft, warnings: list[str], *,
             citations: dict[str, Citation] | None = None, conversational: bool = False) -> InvestigationResponse:
    """Resolve model references only through source actually returned during this run."""
    checked: dict[str, bool] = {}
    if citations is None:
        citations = {}
    paragraphs = []
    labels = {"hypothesis": "Possible explanation", "suggestion": "Suggested change"}
    for passage in draft.passages:
        refs = []
        for ref in passage.references:
            key = ref.evidence_id
            src = evidence.get(key)
            if not src or not ref.quote.strip() or ref.quote not in src.content:
                break
            if key not in checked:
                original = read(settings, row, src.file_path, src.start_line, src.end_line)
                checked[key] = bool(original and original.commit_sha == src.commit_sha == row.commit_sha
                                    and original.content == src.content)
            if not checked[key]:
                break
            refs.append(key)
        if len(refs) != len(passage.references) or (not refs and passage.kind in ("observation", "suggestion")):
            warnings.append("A claim was omitted because its supporting source could not be verified.")
            continue
        markers = []
        for key in dict.fromkeys(refs):
            if key not in citations:
                citations[key] = Citation(id=str(len(citations) + 1), **evidence[key].model_dump())
            markers.append(f"[{citations[key].id}]")
        text = passage.text.strip()
        if passage.kind in labels:
            text = f"{labels[passage.kind]} — {text}"
        paragraphs.append(" ".join([text, *markers]))

    if not citations and not conversational:
        paragraphs.insert(0, "I couldn’t verify an answer from this snapshot. Share a relevant file, traceback or reproduction steps.")
    return InvestigationResponse(
        status="insufficient_evidence" if not citations else "partial" if warnings else "completed",
        answer="\n\n".join(paragraphs), commit_sha=row.commit_sha,
        citations=list(citations.values()), warnings=list(dict.fromkeys(warnings)),
    )
