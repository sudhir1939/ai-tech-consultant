"""All settings in one place. Values come from the .env file at the repo root,
with safe defaults so the project runs without editing anything."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

TASK_DIR = Path(__file__).resolve().parent.parent  # task1-knowledge-brain/
REPO_ROOT = TASK_DIR.parent  # ai-tech-consultant/

load_dotenv(REPO_ROOT / ".env")


def _env(name: str, default: str) -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    # Where we keep the database and the raw downloaded pages (ignored by git).
    data_dir: Path = TASK_DIR / "data"

    # Source help center.
    sitemap_url: str = _env(
        "KB_SITEMAP_URL", "https://support.brilliantdirectories.com/support/sitemap.xml"
    )

    # Politeness: at most 2 requests at a time, and a pause after each one.
    crawl_concurrency: int = int(_env("KB_CRAWL_CONCURRENCY", "2"))
    crawl_delay_seconds: float = float(_env("KB_CRAWL_DELAY_SECONDS", "1.0"))
    crawl_max_attempts: int = int(_env("KB_CRAWL_MAX_ATTEMPTS", "4"))
    crawl_timeout_seconds: float = float(_env("KB_CRAWL_TIMEOUT_SECONDS", "20"))
    user_agent: str = _env(
        "KB_USER_AGENT", "AITechConsultant-KnowledgeBrain/0.1 (student capstone; polite crawler)"
    )

    # Which language model to use: "gemini" (free tier, for development)
    # or "anthropic" (Claude, for final evals and demo).
    llm_provider: str = _env("LLM_PROVIDER", "gemini")
    gemini_model: str = _env("GEMINI_MODEL", "gemini-3.5-flash-lite")
    anthropic_model: str = _env("ANTHROPIC_MODEL", "claude-haiku-5-5")

    # API. If KB_API_KEY is set, callers must send it in the X-API-Key header.
    api_key: str = _env("KB_API_KEY", "")
    query_timeout_seconds: float = float(_env("KB_QUERY_TIMEOUT_SECONDS", "60"))

    # Daily update: hour of day (0-23, local time) the server runs sync->crawl->describe->index.
    # Empty string turns the built-in schedule off.
    daily_update_hour: str = _env("KB_DAILY_UPDATE_HOUR", "3")
    describe_per_update: int = int(_env("KB_DESCRIBE_PER_UPDATE", "200"))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kb.db"

    @property
    def raw_html_dir(self) -> Path:
        return self.data_dir / "raw"


settings = Settings()
