"""Settings from environment variables, with safe defaults for a local demo."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(os.environ.get("ARTHANETRA_ROOT", Path(__file__).resolve().parents[2]))


def _load_dotenv() -> None:
    """Read a local .env file. Real environment variables always win."""
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))


_load_dotenv()


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "DATABASE_URL", f"sqlite:///{(ROOT / 'data' / 'arthanetra.db').as_posix()}"
        )
    )
    admin_token: str = field(default_factory=lambda: os.environ.get("ARTHANETRA_ADMIN_TOKEN", ""))
    raw_dir: Path = field(default_factory=lambda: Path(os.environ.get("ARTHANETRA_RAW_DIR", ROOT / "data" / "raw")))
    user_agent: str = field(
        default_factory=lambda: os.environ.get(
            "ARTHANETRA_USER_AGENT", "Mozilla/5.0 (compatible; ArthanetraResearch/1.0)"
        )
    )
    request_gap_seconds: float = field(default_factory=lambda: float(os.environ.get("ARTHANETRA_REQUEST_GAP", "1.0")))
    max_upload_mb: int = field(default_factory=lambda: int(os.environ.get("ARTHANETRA_MAX_UPLOAD_MB", "30")))
    semantic_search: bool = field(default_factory=lambda: os.environ.get("ARTHANETRA_SEMANTIC", "0") == "1")
    public: bool = field(default_factory=lambda: os.environ.get("ARTHANETRA_PUBLIC", "0") == "1")
    local_llm: str = field(default_factory=lambda: os.environ.get("ARTHANETRA_LOCAL_LLM", ""))

    @property
    def config_dir(self) -> Path:
        return ROOT / "config"

    @property
    def data_dir(self) -> Path:
        return ROOT / "data"


def get_settings() -> Settings:
    return Settings()
