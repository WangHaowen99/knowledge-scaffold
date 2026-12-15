from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings, all read from ``KBS_*`` environment variables."""

    model_config = SettingsConfigDict(env_prefix="KBS_", extra="ignore")

    llm_base_url: str = ""
    llm_api_key: str = ""
    mineru_timeout_s: float = 600.0
    mineru_concurrency: int = 1
    mineru_scanned_chars_per_page: int = 50
    asr_enabled: bool = False
    asr_api_url: str = ""
    asr_api_key: str = ""
    asr_model: str = "whisper-1"
    asr_timeout_s: float = 900.0
    asr_concurrency: int = 1


@lru_cache
def get_settings() -> Settings:
    return Settings()
