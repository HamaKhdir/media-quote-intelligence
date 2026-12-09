"""Application settings, loaded from environment variables / .env.

Every setting is typed and validated at start-up: a missing or malformed
value stops the process immediately with a clear message (fail fast),
instead of surfacing later as an obscure runtime error.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="QUOTES_",
        # The repo-level .env is shared with docker compose; a backend-local
        # .env (if present) overrides it.
        env_file=(REPO_ROOT / ".env", BACKEND_DIR / ".env"),
        extra="ignore",
    )

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = Field(..., description="SQLAlchemy URL, e.g. postgresql+psycopg://...")
    log_level: str = "INFO"
    data_dir: Path = REPO_ROOT / "data"

    # HTTP collection
    user_agent: str = "media-quote-intelligence/0.1 (research prototype)"
    http_timeout_s: float = 30.0
    per_host_delay_s: float = 1.0

    # LLM — SecretStr keeps the key out of logs, reprs and tracebacks.
    anthropic_api_key: SecretStr | None = None
    llm_select_model: str = "claude-haiku-5-5"
    daily_llm_budget_usd: float = 1.00
    # The evaluation's second labeller; must differ from the model under test.
    eval_second_model: str = "claude-sonnet-5-5"

    # Embeddings for claims: a small local model, no API key or cost.
    embedding_model: str = "BAAI/bge-small-en-v1.5"

    @property
    def snapshots_dir(self) -> Path:
        """Raw HTML snapshots (audit trail). Never committed to git."""
        path = self.data_dir if self.data_dir.is_absolute() else BACKEND_DIR / self.data_dir
        path = path.resolve() / "snapshots"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def models_dir(self) -> Path:
        """Downloaded embedding models (a cache, never committed)."""
        path = self.data_dir if self.data_dir.is_absolute() else BACKEND_DIR / self.data_dir
        path = path.resolve() / "models"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def reports_dir(self) -> Path:
        """Daily Markdown reports."""
        path = self.data_dir if self.data_dir.is_absolute() else BACKEND_DIR / self.data_dir
        path = path.resolve() / "reports"
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    return Settings()  # values come from the environment
