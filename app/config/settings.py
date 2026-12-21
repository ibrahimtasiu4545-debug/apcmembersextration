"""Application settings and path management (PyInstaller-ready)."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.config.constants import DEFAULT_LOGIN_URL, DEFAULT_PORTAL_URL


def get_app_base_dir() -> Path:
    """Return the application base directory (handles PyInstaller frozen mode)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def get_default_data_dir() -> Path:
    """Return the persistent local data directory for DB and config."""
    data_dir = get_app_base_dir() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_default_exports_dir() -> Path:
    """Return the default exports root directory."""
    exports_dir = get_app_base_dir() / "APC_Membership_Exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    return exports_dir


def _resolve_portable_path(raw: str, default_path: Path) -> str:
    """Resolve relative paths against the app base directory so the project is portable across drives."""
    text = (raw or "").strip()
    if not text:
        return str(default_path)
    p = Path(text)
    if not p.is_absolute():
        return str((get_app_base_dir() / p).resolve())
    return str(p)


def _to_portable_path(raw: str) -> str:
    """Store paths inside the project folder as relative paths for drive portability."""
    text = (raw or "").strip()
    if not text:
        return text
    base = get_app_base_dir().resolve()
    p = Path(text)
    resolved = (base / p).resolve() if not p.is_absolute() else p.resolve()
    try:
        return resolved.relative_to(base).as_posix()
    except ValueError:
        return str(resolved)


@dataclass
class AppSettings:
    """Persistent application settings (never stores raw passwords or tokens)."""

    portal_url: str = DEFAULT_PORTAL_URL
    login_url: str = DEFAULT_LOGIN_URL
    portal_username: str = ""
    headless_browser: bool = False
    exports_root_dir: str = field(default_factory=lambda: str(get_default_exports_dir()))
    database_path: str = field(
        default_factory=lambda: str(get_default_data_dir() / "apc_membership.db")
    )
    default_page_size: int = 25
    default_delay_seconds: float = 0.4
    default_detail_delay_seconds: float = 0.2
    default_max_retries: int = 3
    db_batch_size: int = 100
    photo_max_dimension: int = 320
    photo_jpeg_quality: int = 80
    photo_workers: int = 3
    detail_concurrency_initial: int = 5
    detail_concurrency_min: int = 2
    detail_concurrency_max: int = 15
    block_non_essential_assets: bool = True
    retention_days: int = 90
    encrypt_sensitive_exports: bool = False
    allow_photo_capture: bool = True
    auto_resume_unfinished_jobs: bool = True

    def __post_init__(self) -> None:
        self.exports_root_dir = _resolve_portable_path(
            self.exports_root_dir, get_default_exports_dir()
        )
        self.database_path = _resolve_portable_path(
            self.database_path, get_default_data_dir() / "apc_membership.db"
        )

    @classmethod
    def config_file_path(cls) -> Path:
        return get_default_data_dir() / "settings.json"

    @classmethod
    def load(cls) -> "AppSettings":
        path = cls.config_file_path()
        if not path.exists():
            settings = cls()
            settings.save()
            return settings
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            valid_fields = {f for f in cls.__dataclass_fields__}
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            return cls(**filtered)
        except Exception:
            return cls()

    def save(self) -> None:
        path = self.config_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(self)
        payload["exports_root_dir"] = _to_portable_path(self.exports_root_dir)
        payload["database_path"] = _to_portable_path(self.database_path)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
