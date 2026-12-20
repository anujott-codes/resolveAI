from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", hide_input_in_errors=True)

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
