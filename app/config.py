"""Application configuration loaded from environment variables.

A single Settings object is imported across the app (DB, queue, LLM, API).
All values have sensible defaults so `docker compose up` works with no manual
setup; override any of them via environment variables / the .env file.
"""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Database (PostgreSQL) ---
    database_url: str = "postgresql+psycopg2://postgres:postgres@postgres:5432/transactions"

    # --- Redis / RQ ---
    redis_url: str = "redis://redis:6379/0"
    queue_name: str = "transactions"

    # --- Where uploaded CSVs are stored (shared volume between api & worker) ---
    upload_dir: str = "/data/uploads"

    # --- LLM (Ollama) ---
    # Worker runs in Docker but Ollama runs on the host -> host.docker.internal.
    ollama_base_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "gemma3:4b"
    ollama_timeout: float = 120.0
    llm_batch_size: int = 15
    llm_max_retries: int = 3
    llm_backoff_base: float = 1.0  # seconds; exponential: base * 2**attempt

    # If True and Ollama is unreachable, fall back to a deterministic stub so the
    # pipeline still completes (the affected batches are marked llm_failed).
    llm_allow_fallback: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
