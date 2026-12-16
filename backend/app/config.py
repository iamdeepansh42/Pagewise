from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://pagewise:pagewise@localhost:5432/pagewise"
    jwt_secret: str = "dev-only-change-me"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"
    gemini_embedding_dimensions: int = 1536
    gemini_timeout_ms: int = 60_000
    gemini_retry_attempts: int = 2
    cors_origins: str = "http://localhost:3000"
    upload_dir: str = "./data/uploads"

    @property
    def gemini_enabled(self) -> bool:
        return bool(self.gemini_api_key and self.gemini_api_key.strip())

    @property
    def embedding_signature(self) -> str:
        return f"gemini:{self.gemini_embedding_model}:{self.gemini_embedding_dimensions}"

    # Resolve the repository .env from this module so local startup works from
    # either the repository root or backend/; process and container env vars
    # still take precedence over this file.
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        extra="ignore",
    )


settings = Settings()
