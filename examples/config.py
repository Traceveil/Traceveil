from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATABASE_URL: str = Field(alias="DATABASE_URL")
    TRACE_ENCRYPTION_KEY: str = Field(alias="TRACE_ENCRYPTION_KEY")

    TRACEVEIL_ENABLED: bool = Field(alias="TRACEVEIL_ENABLED")
    TRACEVEIL_DASHBOARD_USERNAME: str | None = Field(
        alias="TRACEVEIL_DASHBOARD_USERNAME", default=None
    )
    TRACEVEIL_DASHBOARD_PASSWORD: SecretStr | None = Field(
        alias="TRACEVEIL_DASHBOARD_PASSWORD", default=None
    )

    @model_validator(mode="after")
    def _require_dashboard_credentials(self) -> Settings:
        if self.TRACEVEIL_ENABLED and not (
            self.TRACEVEIL_DASHBOARD_USERNAME and self.TRACEVEIL_DASHBOARD_PASSWORD
        ):
            raise ValueError(
                "TRACEVEIL_DASHBOARD_USERNAME and TRACEVEIL_DASHBOARD_PASSWORD "
                "are required when TRACEVEIL_ENABLED is true."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore
