"""Runtime configuration and directory management for ClipForge."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
VIDEOS_DIR = DATA_DIR / "videos"
PROJECTS_DIR = DATA_DIR / "projects"
EXPORTS_DIR = DATA_DIR / "exports"
STATIC_DIR = BASE_DIR / "static"
SCHEDULE_QUEUE_PATH = DATA_DIR / "schedule_queue.json"
PROJECTS_INDEX_PATH = DATA_DIR / "projects_index.json"

ENV_PATH = BASE_DIR / ".env"
if ENV_PATH.exists():
    load_dotenv(ENV_PATH)

for directory in (DATA_DIR, UPLOADS_DIR, VIDEOS_DIR, PROJECTS_DIR, EXPORTS_DIR, STATIC_DIR):
    directory.mkdir(parents=True, exist_ok=True)


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text atomically via a temp file so shutting down mid-write never corrupts JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding=encoding)
    tmp_path.replace(path)


def get_runtime_settings() -> dict[str, object]:
    """Return safe, redacted runtime settings for API status checks."""
    aria2_installed = shutil.which("aria2c") is not None
    try:
        import faster_whisper  # noqa: F401
        whisper_installed = True
    except ImportError:
        whisper_installed = False
    return {
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY")),
        "openai_configured": bool(os.getenv("OPENAI_API_KEY")),
        "youtube_has_client_id": bool(os.getenv("YOUTUBE_CLIENT_ID")),
        "youtube_has_client_secret": bool(os.getenv("YOUTUBE_CLIENT_SECRET")),
        "youtube_has_refresh_token": bool(os.getenv("YOUTUBE_REFRESH_TOKEN")),
        "youtube_oauth_ready": bool(
            os.getenv("YOUTUBE_CLIENT_ID") and os.getenv("YOUTUBE_CLIENT_SECRET")
        ),
        "youtube_configured": bool(
            os.getenv("YOUTUBE_CLIENT_ID")
            and os.getenv("YOUTUBE_CLIENT_SECRET")
            and os.getenv("YOUTUBE_REFRESH_TOKEN")
        ),
        "instagram_has_token": bool(os.getenv("INSTAGRAM_ACCESS_TOKEN")),
        "instagram_has_user_id": bool(os.getenv("INSTAGRAM_USER_ID")),
        "instagram_configured": bool(
            os.getenv("INSTAGRAM_ACCESS_TOKEN") and os.getenv("INSTAGRAM_USER_ID")
        ),
        "watermark_channel_name": os.getenv("WATERMARK_CHANNEL_NAME", "").strip(),
        "ai_provider": (
            "gemini"
            if os.getenv("GEMINI_API_KEY")
            else ("openai" if os.getenv("OPENAI_API_KEY") else "local")
        ),
        "aria2_installed": aria2_installed,
        "download_engine": "aria2c 16×" if aria2_installed else "yt-dlp 16× chunked",
        "whisper_installed": whisper_installed,
        "whisper_model": (os.getenv("WHISPER_MODEL") or "small").strip().lower(),
    }


def update_env_values(updates: dict[str, str]) -> None:
    """Persist optional API keys and settings to .env and current process env safely."""
    allowed = {
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "YOUTUBE_CLIENT_ID",
        "YOUTUBE_CLIENT_SECRET",
        "YOUTUBE_REFRESH_TOKEN",
        "INSTAGRAM_ACCESS_TOKEN",
        "INSTAGRAM_USER_ID",
        "WATERMARK_CHANNEL_NAME",
        "WHISPER_MODEL",
    }
    existing: dict[str, str] = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            existing[k.strip()] = v.strip()

    for key, value in updates.items():
        if key not in allowed:
            continue
        cleaned = (value or "").strip()
        if cleaned == "__KEEP__":
            continue
        existing[key] = cleaned
        if cleaned:
            os.environ[key] = cleaned
        else:
            os.environ.pop(key, None)

    lines = [f"{k}={v}" for k, v in existing.items()]
    atomic_write_text(ENV_PATH, "\n".join(lines) + "\n", encoding="utf-8")
