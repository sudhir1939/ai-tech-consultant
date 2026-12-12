"""All settings in one place, read from the .env file at the repo root. Safe defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

TASK_DIR = Path(__file__).resolve().parent.parent  # task3-meeting-to-scope/
load_dotenv(TASK_DIR.parent / ".env")


def _env(name: str, default: str) -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    db_path: Path = Path(_env("SCOPE_DB", str(TASK_DIR / "data" / "scope.db")))
    port: int = int(_env("SCOPE_PORT", "8003"))

    # Task 1. Task 3 only talks to it over HTTP.
    knowledge_url: str = _env("KB_URL", "http://127.0.0.1:8001")
    knowledge_api_key: str = _env("KB_API_KEY", "")
    knowledge_timeout_seconds: float = float(_env("KB_CLIENT_TIMEOUT_SECONDS", "60"))
    knowledge_concurrency: int = int(_env("SCOPE_KB_CONCURRENCY", "2"))

    llm_provider: str = _env("LLM_PROVIDER", "gemini")
    gemini_model: str = _env("GEMINI_MODEL", "gemini-3.5-flash-lite")
    anthropic_model: str = _env("ANTHROPIC_MODEL", "claude-haiku-5-5")
    # Requests per minute we allow ourselves (the Gemini free tier allows 15; Task 1 shares it).
    llm_requests_per_minute: int = int(_env("SCOPE_LLM_RPM", "8"))

    # Long transcripts are read in parts of about this many words, with a few turns of overlap.
    chunk_words: int = int(_env("SCOPE_CHUNK_WORDS", "1200"))
    chunk_overlap_turns: int = int(_env("SCOPE_CHUNK_OVERLAP_TURNS", "4"))
    max_transcript_chars: int = int(_env("SCOPE_MAX_TRANSCRIPT_CHARS", "400000"))

    def model_for(self, agent: str) -> tuple[str, str]:
        """(provider, model) for one agent. Override one agent with e.g.
        SCOPE_MODEL_ESTIMATOR=anthropic:claude-opus-5-5 (routing across models)."""
        override = os.getenv(f"SCOPE_MODEL_{agent.upper()}", "").strip()
        if override:
            provider, _, model = override.partition(":")
            if not model:
                raise ValueError(f"SCOPE_MODEL_{agent.upper()} must look like provider:model")
            return provider, model
        return self.llm_provider, self.anthropic_model if self.llm_provider == "anthropic" else self.gemini_model


settings = Settings()
