"""Application self-updates through GitHub Releases.

The app asks ``https://api.github.com/repos/<owner>/<repo>/releases/latest``
(anonymous access is fine for public repositories), compares the release tag
with the running version, and can download the installer asset and launch it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from . import __version__, config

GITHUB_API = "https://api.github.com"
USER_AGENT = f"YouTubeUniversity/{__version__} (update-check)"
INSTALLER_HINTS = ("setup", "installer")


class UpdateError(RuntimeError):
    """Update information could not be fetched or the download failed."""


@dataclass
class ReleaseInfo:
    tag: str = ""
    version: str = ""
    name: str = ""
    notes: str = ""
    html_url: str = ""
    published_at: str = ""
    installer_name: str = ""
    installer_url: str = ""
    installer_size: int = 0
    assets: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_installer(self) -> bool:
        return bool(self.installer_url)


@dataclass
class UpdateCheck:
    current: str
    latest: str = ""
    update_available: bool = False
    release: Optional[ReleaseInfo] = None
    repo: str = ""
    error: str = ""


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def parse_version(text: Any) -> tuple[int, ...]:
    """'v1.2.3' / 'release-2.0.1-beta' -> (1, 2, 3) / (2, 0, 1); invalid -> ()."""
    if not text:
        return ()
    match = re.search(r"(\d+(?:\.\d+)*)", str(text).strip())
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(remote: Any, local: Any) -> bool:
    """True when ``remote`` is a strictly higher version than ``local``."""
    r, l = parse_version(remote), parse_version(local)
    if not r or not l:
        return False
    length = max(len(r), len(l))
    r = r + (0,) * (length - len(r))
    l = l + (0,) * (length - len(l))
    return r > l


def pick_installer_asset(assets: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Choose the Windows installer among release assets (prefers *Setup*.exe)."""
    exes = [a for a in assets or [] if str(a.get("name", "")).lower().endswith(".exe")]
    for asset in exes:
        name = str(asset.get("name", "")).lower()
        if any(hint in name for hint in INSTALLER_HINTS):
            return asset
    return exes[0] if exes else None


def format_size(num: Any) -> str:
    try:
        value = float(num)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _default_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    return session


# ---------------------------------------------------------------------------
# GitHub Releases lookup
# ---------------------------------------------------------------------------

def fetch_latest_release(
    repo: str,
    session: Optional[requests.Session] = None,
    timeout: int = 12,
) -> Optional[ReleaseInfo]:
    """Return the latest published release, or ``None`` when there is none."""
    repo = str(repo or "").strip().strip("/")
    if not repo or "/" not in repo:
        raise UpdateError(f"Invalid GitHub repository '{repo}'. Expected the form owner/name.")
    http = session or _default_session()
    try:
        resp = http.get(f"{GITHUB_API}/repos/{repo}/releases/latest", timeout=timeout)
    except requests.RequestException as exc:
        raise UpdateError(f"Could not reach GitHub: {exc}") from exc
    if resp.status_code == 404:
        return None  # no releases published yet (or repository not public)
    if resp.status_code == 403:
        raise UpdateError("GitHub API rate limit reached (HTTP 403). Try again later.")
    if resp.status_code >= 400:
        raise UpdateError(f"GitHub answered HTTP {resp.status_code}.")
    try:
        data = resp.json()
    except ValueError as exc:
        raise UpdateError("GitHub returned an unexpected response.") from exc
    if not isinstance(data, dict):
        return None

    tag = str(data.get("tag_name") or data.get("name") or "")
    version = ".".join(str(p) for p in parse_version(tag)) or tag.lstrip("vV")
    assets = [
        asset for asset in (data.get("assets") or [])
        if isinstance(asset, dict) and asset.get("browser_download_url")
    ]
    installer = pick_installer_asset(assets)
    return ReleaseInfo(
        tag=tag,
        version=version,
        name=str(data.get("name") or tag),
        notes=str(data.get("body") or ""),
        html_url=str(data.get("html_url") or f"https://github.com/{repo}/releases"),
        published_at=str(data.get("published_at") or ""),
        installer_name=str(installer.get("name") or "") if installer else "",
        installer_url=str(installer.get("browser_download_url") or "") if installer else "",
        installer_size=int(installer.get("size") or 0) if installer else 0,
        assets=assets,
    )


def check_for_update(
    repo: Optional[str] = None,
    current: Optional[str] = None,
    session: Optional[requests.Session] = None,
    timeout: int = 12,
) -> UpdateCheck:
    """Compare the latest GitHub release against the running version."""
    repo = str(repo or config.GITHUB_REPO).strip()
    current = current or __version__
    result = UpdateCheck(current=current, repo=repo)
    try:
        release = fetch_latest_release(repo, session=session, timeout=timeout)
    except UpdateError as exc:
        result.error = str(exc)
        return result
    if release is None:
        result.error = f"No releases found for {repo}."
        return result
    result.release = release
    result.latest = release.version or release.tag
    result.update_available = is_newer(result.latest, current)
    return result


# ---------------------------------------------------------------------------
# Download & install
# ---------------------------------------------------------------------------

def default_download_dir() -> Path:
    return config.DATA_DIR / "updates"


def download_file(
    url: str,
    dest: Path | str,
    progress: Optional[Callable[[float], None]] = None,
    cancel: Optional[threading.Event] = None,
    timeout: int = 30,
    chunk_size: int = 256 * 1024,
) -> Path:
    """Download ``url`` to ``dest``; ``progress(fraction)`` is called as data arrives."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/octet-stream"}
    try:
        with requests.get(url, headers=headers, stream=True, timeout=timeout) as resp:
            if resp.status_code >= 400:
                raise UpdateError(f"Download failed (HTTP {resp.status_code}).")
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=chunk_size):
                    if cancel is not None and cancel.is_set():
                        raise UpdateError("Download cancelled.")
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(min(1.0, done / total) if total else 0.0)
    except requests.RequestException as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise UpdateError(f"Download failed: {exc}") from exc
    except UpdateError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, dest)
    if progress:
        progress(1.0)
    return dest


def launch_installer(path: Path | str) -> None:
    """Start the downloaded installer as a detached process."""
    path = Path(path)
    if not path.is_file():
        raise UpdateError(f"Installer not found: {path}")
    subprocess.Popen([str(path)], close_fds=True)
