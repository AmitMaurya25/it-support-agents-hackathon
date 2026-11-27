"""Central settings loaded from environment / .env. Import `settings` everywhere."""
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
# A line like `KEY=   # comment` is parsed by dotenv as the comment text; treat such values as empty.
for _k, _v in list(os.environ.items()):
    if _v.strip().startswith("#"):
        os.environ[_k] = ""


def _p(v: str) -> Path:
    p = Path(v)
    return p if p.is_absolute() else ROOT / p


def _embeddings_provider() -> str:
    """auto = OpenAI embeddings when OPENAI_API_KEY is set, otherwise the offline local embedder."""
    p = os.getenv("EMBEDDINGS_PROVIDER", "auto").strip().lower()
    if p == "auto":
        return "openai" if os.getenv("OPENAI_API_KEY") and os.getenv("LLM_PROVIDER", "openai") == "openai" else "local"
    return p


@dataclass(frozen=True)
class Settings:
    llm_provider: str = os.getenv("LLM_PROVIDER", "openai")
    # hackathon guide: OPENAI_MODEL (default gpt-4.1-mini); LLM_MODEL still works
    llm_model: str = os.getenv("OPENAI_MODEL") or os.getenv("LLM_MODEL", "gpt-4.1-mini")
    # cost control: per-call timeout, output cap, and a hard cap on real model calls per process
    llm_timeout_s: float = float(os.getenv("LLM_TIMEOUT_S", "45"))
    llm_max_tokens: int = int(os.getenv("LLM_MAX_TOKENS", "1200"))
    llm_call_budget: int = int(os.getenv("LLM_CALL_BUDGET", "5000"))
    embeddings_provider: str = _embeddings_provider()
    embeddings_model: str = os.getenv("EMBEDDINGS_MODEL", "text-embedding-3-small")
    db_path: Path = _p(os.getenv("DB_PATH", "data/app.db"))
    chroma_dir: Path = _p(os.getenv("CHROMA_DIR", "data/chroma"))
    upload_dir: Path = _p(os.getenv("UPLOAD_DIR", "data/uploads"))
    prompts_dir: Path = ROOT / "app" / "prompts"
    # Part 4: articles approved by a manager live here (kept across `kb.seed --reset`)
    published_dir: Path = _p(os.getenv("PUBLISHED_DIR", "kb/published"))
    # duplicate check threshold for Agent 4 drafts (tune with real embeddings; local demo embedder scores lower)
    dup_threshold: float = float(os.getenv("DUP_THRESHOLD", "0.85"))
    kb_dir: Path = ROOT / "kb"
    # CRAG thresholds (tune against the CampusX notebooks)
    crag_upper: float = float(os.getenv("CRAG_UPPER", "0.7"))
    crag_lower: float = float(os.getenv("CRAG_LOWER", "0.3"))
    top_k: int = int(os.getenv("TOP_K", "6"))
    max_upload_mb: int = int(os.getenv("MAX_UPLOAD_MB", "10"))


settings = Settings()
for _d in (settings.db_path.parent, settings.chroma_dir, settings.upload_dir, settings.published_dir):
    _d.mkdir(parents=True, exist_ok=True)
