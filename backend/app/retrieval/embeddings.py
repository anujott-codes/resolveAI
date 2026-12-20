import re

import httpx
from pydantic import BaseModel, FiniteFloat, ValidationError

from app.core.config import Settings
from app.ingestion.repository import IndexFailure


class Vector(BaseModel):
    values: list[FiniteFloat]


class BatchResponse(BaseModel):
    embeddings: list[Vector]


class Embeddings:
    def __init__(self, settings: Settings) -> None:
        if not settings.gemini_api_key or not settings.gemini_api_key.get_secret_value().strip():
            raise IndexFailure("Set GEMINI_API_KEY in backend/.env and restart the API.")
        self.key = settings.gemini_api_key
        self.model = settings.embedding_model
        self.dimension = settings.embedding_dimensions

    @staticmethod
    def count(text: str) -> int:
        # Estimate locally to avoid sending every source line for token counting.
        return max(len(re.findall(r"\w+|[^\w\s]", text)), (len(text.encode()) + 3) // 4)

    def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        requests = []
        for text in texts:
            if query:
                prompt = f"task: code retrieval | query: {text}"
            else:
                title, _, content = text.partition("\n")
                prompt = f"title: {title.strip()} | text: {content}"
            requests.append({
                "model": f"models/{self.model}",
                "content": {"parts": [{"text": prompt}]},
                "outputDimensionality": self.dimension,
            })
        try:
            response = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:batchEmbedContents",
                headers={"x-goog-api-key": self.key.get_secret_value().strip()},
                json={"requests": requests}, timeout=httpx.Timeout(60, connect=5),
            )
        except httpx.RequestError:
            raise IndexFailure("Could not reach Gemini. Retry later.") from None
        if response.status_code == 429:
            raise IndexFailure("Gemini quota or rate limit reached. Retry later.")
        if response.status_code in (400, 401, 403):
            raise IndexFailure("Gemini rejected the request. Check the API key and model access.")
        if not response.is_success:
            raise IndexFailure("Gemini embedding service unavailable. Retry later.")
        try:
            vectors = BatchResponse.model_validate_json(response.content).embeddings
        except ValidationError:
            raise IndexFailure("Invalid Gemini embedding response.") from None
        if len(vectors) != len(texts) or any(len(v.values) != self.dimension or not any(v.values) for v in vectors):
            raise IndexFailure("Gemini returned incomplete or incompatible vectors.")
        return [v.values for v in vectors]
