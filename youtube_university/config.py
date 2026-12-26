"""Paths, constants and persisted user settings for YouTube University."""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

APP_NAME = "YouTube University"
APP_VERSION = "1.7.0"

#: GitHub repository whose Releases power in-app updates (``owner/name``).
GITHUB_REPO = "thfritzmann/youtube-university"

# When compiled with PyInstaller the executable lives in the install folder
# (read-only-ish) while bundled resources are unpacked to sys._MEIPASS.
# Settings/playlists/token must live in a per-user writable folder instead.
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # Folder containing the installed executable (shortcut working dir, docs fallback).
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
    _local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home() / ".local" / "share")
    _DEFAULT_DATA_DIR = Path(_local) / "YouTubeUniversity" / "data"
else:
    # Source checkout: project root = folder that contains the ``youtube_university`` package.
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    RESOURCE_DIR = PROJECT_ROOT
    _DEFAULT_DATA_DIR = PROJECT_ROOT / "data"

# Everything the app writes lives under ``data/`` (project folder in a source
# checkout, %LOCALAPPDATA%\YouTubeUniversity\data when installed).
# YTU_DATA_DIR lets tests / power users relocate it.
DATA_DIR = Path(os.environ.get("YTU_DATA_DIR") or _DEFAULT_DATA_DIR)

SETTINGS_FILE = DATA_DIR / "settings.json"
LIBRARY_FILE = DATA_DIR / "library.json"
PLAYLISTS_FILE = DATA_DIR / "playlists.json"
TOKEN_FILE = DATA_DIR / "token.json"

# Scope needed to create playlists, insert items and delete items in the
# signed-in user's own account.
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube"]

# Google Cloud OAuth "Desktop app" client secret. The user downloads it from
# the Google Cloud console (see docs/GOOGLE_SETUP.md) and drops it in the
# project folder. Any file called client_secret*.json is picked up.
CLIENT_SECRET_PATTERNS = ("client_secret*.json", "data/client_secret*.json")

DEFAULT_SETTINGS: dict[str, Any] = {
    # Topic / query generation
    "max_topics": 5,
    "queries_per_topic": 2,
    # Video selection
    "videos_per_topic": 10,
    "max_videos": 100,
    "min_duration_seconds": 180,  # 3 minutes
    "max_duration_seconds": 0,  # 0 = no upper limit
    "max_per_channel": 2,
    "results_per_query": 20,
    "min_score": 1.0,
    # New playlist defaults
    "privacy": "unlisted",
    # Living-playlist updates
    "max_new_per_update": 4,
    "update_interval_hours": 24,
    "auto_update_enabled": True,
    "auto_update_on_launch": True,
    # Textbook search
    "search_results_limit": 20,
    "google_books_api_key": "",  # optional; raises Google Books quota
    # Auth / browser
    "client_secret_path": "",
    "scrape_timeout_seconds": 40,
    "headless": True,
    # Application updates (GitHub Releases)
    "github_repo": GITHUB_REPO,
    "check_updates_on_launch": True,
    # Telegram notifications when videos are added to playlists.
    # The bot token is a secret: it belongs in the local settings file only.
    "telegram_notifications": True,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
}


def deep_copy_defaults() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_SETTINGS)


def merge_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    """Return defaults overlaid with ``settings`` (unknown keys kept)."""
    merged = deep_copy_defaults()
    if settings:
        merged.update({k: v for k, v in settings.items() if v is not None})
    return merged


def ensure_data_dir(data_dir: Path | str | None = None) -> Path:
    path = Path(data_dir) if data_dir else DATA_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def resource_path(*parts: str) -> Path:
    """Locate a bundled resource (docs, examples) in both source and frozen builds."""
    bundled = RESOURCE_DIR.joinpath(*parts)
    if bundled.exists():
        return bundled
    return PROJECT_ROOT.joinpath(*parts)


def _paths(data_dir: Path | str | None = None) -> dict[str, Path]:
    if data_dir is None:
        return {
            "data_dir": DATA_DIR,
            "settings": SETTINGS_FILE,
            "library": LIBRARY_FILE,
            "playlists": PLAYLISTS_FILE,
            "token": TOKEN_FILE,
        }
    base = Path(data_dir)
    return {
        "data_dir": base,
        "settings": base / "settings.json",
        "library": base / "library.json",
        "playlists": base / "playlists.json",
        "token": base / "token.json",
    }


def load_settings(data_dir: Path | str | None = None) -> dict[str, Any]:
    """Read settings.json (creating nothing) and overlay on defaults."""
    path = _paths(data_dir)["settings"]
    raw: dict[str, Any] = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            raw = loaded
    except (OSError, ValueError):
        raw = {}
    return merge_settings(raw)


def save_settings(settings: dict[str, Any], data_dir: Path | str | None = None) -> dict[str, Any]:
    """Persist settings atomically and return the normalised dict."""
    paths = _paths(data_dir)
    paths["data_dir"].mkdir(parents=True, exist_ok=True)
    merged = merge_settings(settings)
    tmp = paths["settings"].with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, paths["settings"])
    return merged


def find_client_secret(explicit: str | None = None) -> Path | None:
    """Locate the Google OAuth client secret JSON, if the user installed one."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get("YTU_CLIENT_SECRET")
    if env:
        candidates.append(Path(env).expanduser())
    settings_path = str(load_settings().get("client_secret_path") or "").strip()
    if settings_path:
        candidates.append(Path(settings_path).expanduser())
    for folder in (PROJECT_ROOT, DATA_DIR.parent, DATA_DIR):
        for pattern in CLIENT_SECRET_PATTERNS:
            candidates.extend(sorted(folder.glob(pattern)))
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def google_books_api_key(settings: dict[str, Any] | None = None) -> str:
    """API key from settings or the GOOGLE_BOOKS_API_KEY / YTU_GOOGLE_BOOKS_KEY env vars."""
    if settings is not None:
        key = str(settings.get("google_books_api_key") or "").strip()
        if key:
            return key
    return (
        os.environ.get("GOOGLE_BOOKS_API_KEY")
        or os.environ.get("YTU_GOOGLE_BOOKS_KEY")
        or ""
    ).strip()
