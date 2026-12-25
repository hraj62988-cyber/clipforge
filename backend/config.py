"""Runtime configuration and directory management for ClipForge."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
PROJECTS_DIR = DATA_DIR / "projects"
EXPORTS_DIR = DATA_DIR / "exports"
STATIC_DIR = BASE_DIR / "static"

ENV_PATH = BASE_DIR / ".env"
if ENV_PATH.exists():
    load_dotenv(ENV_PATH)

for directory in (DATA_DIR, UPLOADS_DIR, PROJECTS_DIR, EXPORTS_DIR, STATIC_DIR):
    directory.mkdir(parents=True, exist_ok=True)


def get_runtime_settings() -> dict[str, object]:
    """Return safe, redacted runtime settings for API status checks."""
    return {
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY")),
        "openai_configured": bool(os.getenv("OPENAI_API_KEY")),
        "youtube_configured": bool(
            os.getenv("YOUTUBE_CLIENT_ID")
            and os.getenv("YOUTUBE_CLIENT_SECRET")
            and os.getenv("YOUTUBE_REFRESH_TOKEN")
        ),
        "instagram_configured": bool(
            os.getenv("INSTAGRAM_ACCESS_TOKEN") and os.getenv("INSTAGRAM_USER_ID")
        ),
        "ai_provider": (
            "gemini"
            if os.getenv("GEMINI_API_KEY")
            else ("openai" if os.getenv("OPENAI_API_KEY") else "local")
        ),
    }


def update_env_values(updates: dict[str, str]) -> None:
    """Persist optional API keys to .env and current process env safely."""
    allowed = {
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "YOUTUBE_CLIENT_ID",
        "YOUTUBE_CLIENT_SECRET",
        "YOUTUBE_REFRESH_TOKEN",
        "INSTAGRAM_ACCESS_TOKEN",
        "INSTAGRAM_USER_ID",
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
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
