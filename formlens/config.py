import os
from dataclasses import dataclass
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    session_secret: str
    https_only: bool
    vlm_base_url: str
    vlm_model: str
    vlm_api_key: str
    vlm_timeout: float
    vlm_reasoning_effort: str
    max_upload_mb: int
    max_pages: int
    max_queued: int
    poll_seconds: float

    @property
    def db_path(self) -> str:
        return str(self.data_dir / "formlens.db")

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"


def load_settings() -> Settings:
    base_url = _env("VLM_BASE_URL")
    if base_url and not base_url.endswith("/"):
        base_url += "/"
    settings = Settings(
        data_dir=Path(_env("DATA_DIR", str(ROOT / "data"))),
        session_secret=_env("SESSION_SECRET"),
        https_only=_env("HTTPS_ONLY", "0").lower() in {"1", "true", "yes"},
        vlm_base_url=base_url,
        vlm_model=_env("VLM_MODEL"),
        vlm_api_key=_env("VLM_API_KEY"),
        vlm_timeout=float(_env("VLM_TIMEOUT", "120")),
        vlm_reasoning_effort=_env("VLM_REASONING_EFFORT"),
        max_upload_mb=int(_env("MAX_UPLOAD_MB", "10")),
        max_pages=int(_env("MAX_PAGES", "4")),
        max_queued=int(_env("MAX_QUEUED", "50")),
        poll_seconds=float(_env("POLL_SECONDS", "2")),
    )
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    return settings
