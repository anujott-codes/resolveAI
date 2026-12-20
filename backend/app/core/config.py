from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", hide_input_in_errors=True)

    repository_storage_path: Path = Path("data/repositories")
    chroma_storage_path: Path = Path("data/chroma")
    bm25_storage_path: Path = Path("data/bm25")
    gemini_api_key: SecretStr | None = None
    llm_model: str = Field(default="gemini-3.8-flash", min_length=1)
    llm_temperature: float | None = Field(default=None, ge=0, le=2)
    agent_max_iterations: int = Field(default=6, ge=1, le=20)
    agent_max_tool_calls: int = Field(default=12, ge=1, le=40)
    agent_timeout_seconds: int = Field(default=120, ge=1, le=600)
    chat_context_turns: int = Field(default=6, ge=1, le=30)
    chat_context_chars: int = Field(default=16000, ge=1000, le=100000)
    action_ttl_minutes: int = Field(default=15, ge=1, le=60)
    agent_max_read_lines: int = Field(default=150, ge=1, le=500)
    embedding_model: Literal["gemini-embedding-2"] = "gemini-embedding-2"
    embedding_dimensions: int = Field(default=768, ge=128, le=3072)
    max_file_size_bytes: int = Field(default=1048576, gt=0)
    max_repository_bytes: int = Field(default=268435456, gt=0)
    max_index_chunks: int = Field(default=50000, gt=0)
    chunk_max_tokens: int = Field(default=220, ge=16, le=1500)
    chunk_overlap_lines: int = Field(default=5, ge=0, le=50)
    retrieval_top_k: int = Field(default=5, ge=1, le=50)
    retrieval_candidates: int = Field(default=20, ge=1, le=100)
    rrf_k: int = Field(default=60, gt=0)

    database_url: str
    jwt_secret: SecretStr
    access_token_minutes: int = Field(default=30, ge=1, le=1440)
    frontend_origin: str = "http://localhost:3000"
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = None
    github_token_key: SecretStr | None = None

    @model_validator(mode="after")
    def validate_github_settings(self) -> "Settings":
        values = (self.github_client_id, self.github_client_secret, self.github_token_key)
        if any(values) and not all(values):
            raise ValueError("Configure GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, and GITHUB_TOKEN_KEY together")
        if self.github_token_key:
            try:
                Fernet(self.github_token_key.get_secret_value())
            except ValueError as exc:
                raise ValueError("GITHUB_TOKEN_KEY must be a generated Fernet key") from exc
        return self

    @field_validator("jwt_secret")
    @classmethod
    def validate_signing_key(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()
        if len(secret.encode()) < 32 or secret == "replace-with-output-of-openssl-rand-hex-32":
            raise ValueError("JWT_SECRET must be a generated secret of at least 32 bytes")
        return value
