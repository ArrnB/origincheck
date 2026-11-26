"""Runtime settings, read from environment variables (and an optional .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Tiny .env loader so we don't need python-dotenv. Real env vars win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR / ".env")


def _bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None or val == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name) or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path(os.getenv("ORIGINCHECK_DATA") or BASE_DIR / "data")

    search_provider: str = (os.getenv("SEARCH_PROVIDER") or "auto").lower()
    brave_api_key: str = os.getenv("BRAVE_API_KEY", "")
    google_api_key: str = os.getenv("GOOGLE_API_KEY", "")
    google_cse_id: str = os.getenv("GOOGLE_CSE_ID", "")
    serpapi_key: str = os.getenv("SERPAPI_KEY", "")

    max_queries: int = _int("MAX_QUERIES", 30)
    max_sources: int = _int("MAX_SOURCES", 20)
    min_match_words: int = _int("MIN_MATCH_WORDS", 8)
    shingle_size: int = 5
    semantic_threshold: float = _float("SEMANTIC_THRESHOLD", 0.80)

    ai_detector: str = (os.getenv("AI_DETECTOR") or "desklib").lower()
    ai_model: str = os.getenv("AI_MODEL") or "desklib/ai-text-detector-v1.01"
    ppl_model: str = os.getenv("PPL_MODEL") or "openai-community/gpt2"
    embed_model: str = os.getenv("EMBED_MODEL") or "sentence-transformers/all-MiniLM-L6-v2"
    enable_perplexity: bool = _bool("ENABLE_PERPLEXITY", True)

    max_upload_mb: int = _int("MAX_UPLOAD_MB", 15)
    # Wikimedia & OpenAlex ask bots to include contact info; set ORIGINCHECK_CONTACT to an email/URL.
    contact: str = os.getenv("ORIGINCHECK_CONTACT", "")

    @property
    def user_agent(self) -> str:
        return f"OriginCheck/0.1 (self-hosted originality checker{'; ' + self.contact if self.contact else ''})"


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
