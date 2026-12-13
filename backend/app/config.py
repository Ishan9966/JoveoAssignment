from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    adzuna_app_id: str = Field(default="", validation_alias=AliasChoices("ADZUNA_APP_ID", "ADZUNA_API_ID", "APP_ID"))
    adzuna_app_key: str = Field(default="", validation_alias=AliasChoices("ADZUNA_APP_KEY", "ADZUNA_API_KEY"))
    adzuna_base_url: str = "https://api.adzuna.com/v1/api"
    frontend_origin: str = "http://localhost:5173"
    checkpoint_database_url: str = Field(
        default="",
        validation_alias=AliasChoices("CHECKPOINT_DATABASE_URL", "DATABASE_URL"),
    )

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
