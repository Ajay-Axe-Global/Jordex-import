"""
config.py — Centralized configuration for Jordex Import Manager
================================================================
Every module imports from here. No os.getenv() calls anywhere else.

Usage:
    from config import cfg

    token = cfg.GEMINI_API_KEY
    path  = cfg.SHIPMENTS_DIR / "OI-26145" / "json"
    url   = cfg.JORDEX_OCEAN_URL
"""

import os
import logging
from pathlib import Path
from dotenv import load_dotenv

# Load .env from project root (where run.py lives)
_PROJECT_ROOT = Path(__file__).parent
load_dotenv(_PROJECT_ROOT / ".env")


def _env(key: str, default: str = "") -> str:
    return os.getenv(key, default).strip()


def _env_int(key: str, default: int = 0) -> int:
    try:
        return int(os.getenv(key, str(default)))
    except (ValueError, TypeError):
        return default


def _env_float(key: str, default: float = 0.0) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except (ValueError, TypeError):
        return default


def _env_bool(key: str, default: bool = False) -> bool:
    val = os.getenv(key, str(default)).strip().lower()
    return val in ("true", "1", "yes")


class _Config:
    """Typed, validated configuration singleton."""

    # ── Project Paths ─────────────────────────────────────────
    PROJECT_ROOT:  Path = _PROJECT_ROOT
    SHIPMENTS_DIR: Path = _PROJECT_ROOT / "Shipments"
    DATA_DIR:      Path = _PROJECT_ROOT / "data"
    STATIC_DIR:    Path = _PROJECT_ROOT / "static"

    # ── Data Files (all under data/) ──────────────────────────
    QUEUE_FILE:       Path = _PROJECT_ROOT / "data" / "queue.json"
    TRACKER_FILE:     Path = _PROJECT_ROOT / "data" / "tracker.json"
    LOG_FILE:         Path = _PROJECT_ROOT / "data" / "activity_log.json"
    TOKEN_FILE:       Path = _PROJECT_ROOT / "data" / "token.json"
    WORKER_MODE_FILE: Path = _PROJECT_ROOT / "data" / "worker_mode.json"
    SETTINGS_FILE:    Path = _PROJECT_ROOT / "data" / "import_settings.json"
    DB_FILE:          Path = _PROJECT_ROOT / "data" / "jordex.db"

    # ── Flask ─────────────────────────────────────────────────
    FLASK_SECRET_KEY: str  = _env("FLASK_SECRET_KEY", "dev-secret-key-change-me")
    FLASK_PORT:       int  = _env_int("FLASK_PORT", 5000)
    FLASK_DEBUG:      bool = _env_bool("FLASK_DEBUG", False)

    # ── Gmail OAuth ───────────────────────────────────────────
    GMAIL_CLIENT_ID:     str = _env("GMAIL_CLIENT_ID")
    GMAIL_CLIENT_SECRET: str = _env("GMAIL_CLIENT_SECRET")
    GMAIL_REDIRECT_URI:  str = _env("GMAIL_REDIRECT_URI", "http://localhost:5000/api/gmail/oauth/callback")
    GMAIL_USER:          str = _env("GMAIL_USER")
    GMAIL_API_BASE:      str = "https://www.googleapis.com/gmail/v1"
    GMAIL_AUTH_URL:      str = "https://accounts.google.com/o/oauth2/auth"
    GMAIL_TOKEN_URL:     str = "https://oauth2.googleapis.com/token"
    GMAIL_SCOPES:        str = (
        "https://www.googleapis.com/auth/gmail.readonly "
        "https://www.googleapis.com/auth/gmail.modify "
        "https://www.googleapis.com/auth/spreadsheets"
    )

    # ── Jordex Portal ─────────────────────────────────────────
    JORDEX_EMAIL:    str = _env("JORDEX_IMPORT_EMAIL")
    JORDEX_PASSWORD: str = _env("JORDEX_IMPORT_PASSWORD")
    JORDEX_BASE_URL: str = _env("JORDEX_BASE_URL", "https://jit.jordex.com")

    @property
    def JORDEX_OCEAN_URL(self) -> str:
        path = _env("JORDEX_SHIPMENTS_PATH", "/shipments/ocean")
        return f"{self.JORDEX_BASE_URL}{path}"

    # ── Gemini AI ─────────────────────────────────────────────
    GEMINI_API_KEY:     str = _env("GEMINI_API_KEY")
    GEMINI_MODEL_FAST:  str = _env("GEMINI_MODEL_FAST", "gemini-2.5-flash-lite")
    GEMINI_MODEL_SMART: str = _env("GEMINI_MODEL_SMART", "gemini-2.5-flash-lite")
    GEMINI_MODEL_VISION:str = _env("GEMINI_MODEL_VISION", "gemini-2.5-flash-lite")

    GEMINI_MAX_EXTRACTION_TOKENS:  int = _env_int("GEMINI_MAX_EXTRACTION_TOKENS", 8192)
    GEMINI_MAX_COMPARISON_TOKENS:  int = _env_int("GEMINI_MAX_COMPARISON_TOKENS", 8192)
    GEMINI_MAX_VISION_TOKENS:      int = _env_int("GEMINI_MAX_VISION_TOKENS", 8192)

    GEMINI_API_URL: str = "https://generativelanguage.googleapis.com/v1beta"

    @property
    def GEMINI_FAST_URL(self) -> str:
        return f"{self.GEMINI_API_URL}/models/{self.GEMINI_MODEL_FAST}:generateContent?key={self.GEMINI_API_KEY}"

    @property
    def GEMINI_SMART_URL(self) -> str:
        return f"{self.GEMINI_API_URL}/models/{self.GEMINI_MODEL_SMART}:generateContent?key={self.GEMINI_API_KEY}"

    WORKER_INTERVAL:              int = _env_int("WORKER_INTERVAL", 120)
    WORKER_BATCH_SIZE:            int = _env_int("WORKER_BATCH_SIZE", 5)
    WORKER_MAX_EXTRACTION_THREADS:int = _env_int("WORKER_MAX_EXTRACTION_THREADS", 3)
    WORKER_MAX_TRACKING_THREADS:  int = _env_int("WORKER_MAX_TRACKING_THREADS", 3)

    # ── Browser Automation ────────────────────────────────────
    BROWSER_ZOOM:        float = _env_float("BROWSER_ZOOM", 0.75)
    BROWSER_HEADLESS:    bool  = _env_bool("BROWSER_HEADLESS", False)
    BROWSER_CHROME_PATH: str   = _env("BROWSER_CHROME_PATH", "")

    # ── Logging ───────────────────────────────────────────────
    LOG_LEVEL:     str = _env("LOG_LEVEL", "INFO")
    LOG_MAX_LINES: int = _env_int("LOG_MAX_LINES", 500)

    # ── Validate on load ──────────────────────────────────────
    def validate(self):
        """Check critical config values at startup. Warns, doesn't crash."""
        warnings = []

        if not self.GEMINI_API_KEY:
            warnings.append("GEMINI_API_KEY not set — extraction and comparison will fail")
        if not self.GMAIL_CLIENT_ID:
            warnings.append("GMAIL_CLIENT_ID not set — email features disabled")
        if not self.JORDEX_EMAIL:
            warnings.append("JORDEX_IMPORT_EMAIL not set — browser automation disabled")

        for w in warnings:
            log.warning("CONFIG: %s", w)

        return len(warnings) == 0

    def ensure_dirs(self):
        """Create required directories if they don't exist."""
        self.SHIPMENTS_DIR.mkdir(exist_ok=True)
        self.DATA_DIR.mkdir(exist_ok=True)
        self.STATIC_DIR.mkdir(exist_ok=True)


# ── Logging setup (before anything else imports) ──────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)-15s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("config")


def get_logger(name: str) -> logging.Logger:
    """Get a named logger. Every module calls: log = get_logger(__name__)"""
    return logging.getLogger(name)


# ── Singleton instance ────────────────────────────────────────

cfg = _Config()
cfg.ensure_dirs()
cfg.validate()