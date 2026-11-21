from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(alias="DATABASE_URL", default="sqlite:///traceveil.db")
    trace_encryption_key: str = Field(alias="TRACE_ENCRYPTION_KEY")


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore
