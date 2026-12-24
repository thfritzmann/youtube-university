"""Search YouTube for videos using headless Chrome and parse the result data.

YouTube embeds the first page of search results as a large JSON blob named
``ytInitialData`` inside the results page. Headless Chrome loads the page
(optionally clicking through a consent screen) and we read that JSON straight
out of the page, which is far more stable than chasing CSS class names.

All parsing functions are pure and unit-tested against fixture data.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Iterator, Optional
from urllib.parse import quote_plus

from .browser import BrowserError
from .models import Video

log = logging.getLogger(__name__)

YOUTUBE_SEARCH_URL = "https://www.youtube.com/results?search_query={query}&sp=EgIQAQ%3D%3D"
# sp=EgIQAQ%3D%3D is YouTube's own "Type: Video" filter (no channels/playlists/shorts).

_AGE_UNITS: dict[str, float] = {
    "second": 1.0 / 86400,
    "minute": 1.0 / 1440,
    "hour": 1.0 / 24,
    "day": 1.0,
    "week": 7.0,
    "month": 30.44,
    "year": 365.25,
}

_AGE_RE = re.compile(
    r"(\d+)\s*(second|minute|hour|day|week|month|year)s?\s+ago|(\d+)\s*([smhdwy])\s+ago", re.I
)
_AGE_SHORT = {"s": "second", "m": "minute", "h": "hour", "d": "day", "w": "week", "y": "year"}
_VIEWS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([kmb])?", re.I)
_ASSIGN_RE = re.compile(
    r"(?:var\s+ytInitialData|window\[\"ytInitialData\"\]|window\['ytInitialData'\]|ytInitialData)\s*=\s*"
)


class ScrapeError(RuntimeError):
    """YouTube results could not be retrieved or parsed."""


# ---------------------------------------------------------------------------
# Pure parsing helpers
# ---------------------------------------------------------------------------

def parse_duration(text: Any) -> int:
    """'5:22:09' -> 19329, '53:22' -> 3202, anything unparseable -> 0."""
    if text is None:
        return 0
    if isinstance(text, (int, float)):
        return max(0, int(text))
    parts = str(text).strip().split(":")
    if not parts or not all(p.strip().isdigit() for p in parts):
        return 0
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def parse_view_count(text: Any) -> int:
    """'6,094,175 views' / '6.1M views' / '1.2K views' -> int."""
    s = str(text or "").replace(",", "").strip()
    match = _VIEWS_RE.search(s)
    if not match:
        return 0
    try:
        number = float(match.group(1))
    except ValueError:
        return 0
    multiplier = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get((match.group(2) or "").lower(), 1)
    return int(number * multiplier)


def parse_age_days(text: Any) -> float:
    """'4 years ago' / '2y ago' -> days (1461.0 / 730.5), unknown -> -1."""
    match = _AGE_RE.search(str(text or ""))
    if not match:
        return -1.0
    if match.group(1):
        amount, unit = int(match.group(1)), match.group(2).lower()
    else:
        amount, unit = int(match.group(3)), _AGE_SHORT[match.group(4).lower()]
    return round(amount * _AGE_UNITS[unit], 1)


def _text_of(node: Any) -> str:
    """Text of a YouTube 'text object' (``simpleText`` or ``runs[*].text``)."""
    if not isinstance(node, dict):
        return ""
    if node.get("simpleText"):
        return str(node["simpleText"]).strip()
    runs = node.get("runs")
    if isinstance(runs, list):
        return "".join(str(r.get("text", "")) for r in runs if isinstance(r, dict)).strip()
    return ""


def extract_yt_initial_data(html: str) -> Optional[dict]:
    """Pull the ``ytInitialData`` JSON object out of a YouTube HTML page."""
    if not html:
        return None
    decoder = json.JSONDecoder()
    for match in _ASSIGN_RE.finditer(html):
        start = match.end()
        if start >= len(html) or html[start] != "{":
            continue
        try:
            data, _ = decoder.raw_decode(html, start)
        except ValueError:
            continue
        if isinstance(data, dict) and ("contents" in data or "responseContext" in data or "header" in data):
            return data
    return None


def walk_renderers(data: Any, key: str) -> Iterator[dict]:
    """Yield every dict stored under ``key`` in document order."""
    if isinstance(data, dict):
        for name, value in data.items():
            if name == key and isinstance(value, dict):
                yield value
            else:
                yield from walk_renderers(value, key)
    elif isinstance(data, list):
        for item in data:
            yield from walk_renderers(item, key)


def parse_video_renderer(item: dict[str, Any]) -> Optional[Video]:
    """Convert one ``videoRenderer`` dict into a :class:`Video`."""
    if not isinstance(item, dict):
        return None
    video_id = str(item.get("videoId") or "").strip()
    title = _text_of(item.get("title"))
    if not video_id or not title:
        return None
    # Skip Shorts, live streams and premieres (no fixed duration).
    if (item.get("navigationEndpoint") or {}).get("reelWatchEndpoint"):
        return None
    canonical = str(item.get("canonicalBaseUrl") or "")
    if "/shorts/" in canonical:
        return None
    length_text = _text_of(item.get("lengthText"))
    if not length_text:
        return None

    owner_runs = ((item.get("ownerText") or {}).get("runs") or [])
    channel = ""
    channel_id = ""
    if owner_runs and isinstance(owner_runs[0], dict):
        channel = str(owner_runs[0].get("text") or "").strip()
        try:
            channel_id = str(
                owner_runs[0]["navigationEndpoint"]["browseEndpoint"]["browseId"]
            )
        except (KeyError, TypeError):
            channel_id = ""

    views_text = _text_of(item.get("viewCountText")) or _text_of(item.get("shortViewCountText"))
    published = _text_of(item.get("publishedTimeText"))

    description = ""
    snippets = item.get("detailedMetadataSnippets") or []
    if snippets and isinstance(snippets[0], dict):
        description = _text_of(snippets[0].get("snippetText"))
    if not description:
        description = _text_of(item.get("descriptionSnippet"))

    thumbnail = ""
    thumbs = ((item.get("thumbnail") or {}).get("thumbnails") or [])
    if thumbs and isinstance(thumbs[-1], dict):
        thumbnail = str(thumbs[-1].get("url") or "")
    if not thumbnail:
        thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

    return Video(
        video_id=video_id,
        title=title,
        channel=channel,
        channel_id=channel_id,
        duration=parse_duration(length_text),
        view_count=parse_view_count(views_text),
        published=published,
        age_days=parse_age_days(published),
        description=description,
        thumbnail=thumbnail,
    )


def parse_search_results(data: dict[str, Any]) -> list[Video]:
    """Extract unique, playable videos from a ytInitialData search payload."""
    videos: list[Video] = []
    seen: set[str] = set()
    for item in walk_renderers(data, "videoRenderer"):
        video = parse_video_renderer(item)
        if video is None or video.video_id in seen:
            continue
        seen.add(video.video_id)
        videos.append(video)
    return videos


# ---------------------------------------------------------------------------
# Scraper
# ---------------------------------------------------------------------------

def search_via_http(query: str, limit: int = 20, timeout: int = 25) -> list[Video]:
    """Fallback used when Chrome is unavailable: fetch the results page with requests."""
    import requests

    url = YOUTUBE_SEARCH_URL.format(query=quote_plus(query))
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    data = extract_yt_initial_data(resp.text)
    if not data:
        raise ScrapeError("YouTube response did not contain search data")
    return parse_search_results(data)[:limit]


class YouTubeScraper:
    """Runs YouTube searches through the shared headless Chrome session."""

    def __init__(
        self,
        browser: Any = None,
        headless: bool = True,
        page_timeout: int = 40,
        results_per_query: int = 20,
        http_fallback: bool = True,
    ):
        self._browser = browser
        self._owns_shared_browser = browser is None
        self.headless = headless
        self.page_timeout = page_timeout
        self.results_per_query = max(5, min(int(results_per_query or 20), 20))
        self.http_fallback = http_fallback

    def _active_browser(self) -> Any:
        if self._browser is not None:
            return self._browser
        from . import browser as browser_mod

        return browser_mod.get_browser(headless=self.headless, page_timeout=self.page_timeout)

    def search(self, query: str, limit: Optional[int] = None) -> list[Video]:
        """Search YouTube and return up to ``limit`` videos (default 20)."""
        query = " ".join(str(query or "").split())
        if not query:
            return []
        limit = max(1, int(limit or self.results_per_query))
        url = YOUTUBE_SEARCH_URL.format(query=quote_plus(query))

        videos: list[Video] = []
        error: Optional[Exception] = None
        try:
            browser = self._active_browser()
            data = browser.get_initial_data(url)
            videos = parse_search_results(data)
            if not videos:
                # YouTube occasionally serves a stub page; give it one more try.
                time.sleep(1.2)
                videos = parse_search_results(browser.get_initial_data(url))
        except BrowserError as exc:
            error = exc
            log.warning("Headless YouTube search failed for %r: %s", query, exc)

        if not videos and self.http_fallback:
            try:
                videos = search_via_http(query, limit=limit)
            except Exception as exc:  # noqa: BLE001 - report both failures
                log.warning("HTTP YouTube fallback failed for %r: %s", query, exc)
                error = error or exc

        if not videos and error is not None:
            raise ScrapeError(f"YouTube search failed for {query!r}: {error}")

        for video in videos:
            video.query = query
        return videos[:limit]

    def close(self) -> None:
        """Stop the shared Chrome instance if this scraper created it."""
        if self._owns_shared_browser:
            from . import browser as browser_mod

            browser_mod.shutdown_browser()
