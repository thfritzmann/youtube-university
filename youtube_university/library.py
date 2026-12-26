"""Textbook library helpers: alphabetical ordering and cover-image caching.

The Library tab shows every textbook the user has imported, sorted
alphabetically with cover thumbnails. Covers come from the URLs already
stored in ``Book.cover_url`` (Open Library / Google Books) with an Open
Library ISBN fallback; they are decoded and shrunk to small PNG thumbnails
with Pillow and cached in ``<data dir>/covers/`` so later launches show the
gallery instantly and offline.

``ensure_cover`` never raises: a missing cover, a network error or a missing
Pillow install simply yields ``None`` (the GUI draws a placeholder card).
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

import requests

from . import __version__
from .models import Book

log = logging.getLogger(__name__)

#: Thumbnail box in pixels (big enough for 125-150 % Windows display scaling).
THUMB_SIZE: tuple[int, int] = (240, 360)
#: Smaller images are treated as "no cover" (Open Library serves a 1x1 blank
#: GIF for ISBNs it has no cover for).
MIN_COVER_SIDE = 50
#: Refuse absurdly large downloads.
MAX_COVER_BYTES = 8 * 1024 * 1024
#: How long a "this book has no cover" result is remembered before retrying.
MISSING_RETRY_SECONDS = 7 * 24 * 3600

OL_COVER_ISBN_URL = "https://covers.openlibrary.org/b/isbn/{isbn}-M.jpg"
#: (connect, read) timeouts in seconds - short so a dead host never stalls the gallery
COVER_TIMEOUT: tuple[float, float] = (4.0, 8.0)
USER_AGENT = f"YouTubeUniversity/{__version__} (+https://github.com/thfritzmann/youtube-university)"

_LEADING_ARTICLES = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Alphabetical ordering
# ---------------------------------------------------------------------------

def sort_key(book: Book) -> tuple[str, str, str]:
    """Alphabetical key: title (ignoring a leading "The"/"A"/"An"), author, ISBN."""
    title = " ".join(str(book.title or "").split())
    title = _LEADING_ARTICLES.sub("", title).casefold()
    author = (book.authors[0] if book.authors else "").casefold()
    return (title, author, book.isbn)


def sort_books(books: Iterable[Book]) -> list[Book]:
    """Return the books in alphabetical order (case-insensitive)."""
    return sorted(books, key=sort_key)


def backfill_from_playlists(storage: Any) -> int:
    """One-time migration: copy textbooks referenced by existing playlists into the library.

    Older versions only stored textbooks inside playlist records (and only for
    playlists published to YouTube), so a user upgrading to the Library tab
    would otherwise start with an empty gallery. Runs once per data folder,
    tracked by a ``library.backfilled`` marker, so books the user later
    removes from the library never come back.
    """
    marker = Path(storage.data_dir) / "library.backfilled"
    if marker.exists():
        return 0
    known = {b.key for b in storage.list_books()}
    added = 0
    try:
        records = storage.list_playlists()
    except Exception:  # pragma: no cover - storage problems must not break startup
        records = []
    for record in records:
        for book in record.book_objects():
            if not book.key or book.key in known or not (book.title or book.isbn):
                continue
            known.add(book.key)
            try:
                storage.add_book(book)
                added += 1
            except Exception:  # pragma: no cover - best effort
                log.debug("Could not backfill library with %s", book.title, exc_info=True)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("Textbooks from existing playlists were imported into the library once.\n", encoding="utf-8")
    except OSError:
        pass
    return added


def matches_filter(book: Book, query: str) -> bool:
    """True when ``book`` matches a library filter (title, author, ISBN, publisher)."""
    q = " ".join(str(query or "").split()).casefold()
    if not q:
        return True
    haystack = " ".join([
        book.title, book.subtitle, " ".join(book.authors), book.publisher,
        book.isbn13, book.isbn10, book.published_year,
    ]).casefold()
    return all(part in haystack for part in q.split())


# ---------------------------------------------------------------------------
# Cover cache
# ---------------------------------------------------------------------------

def _cover_stem(book: Book) -> str:
    if book.isbn13:
        return "isbn13-" + re.sub(r"[^0-9Xx]", "", book.isbn13)
    if book.isbn10:
        return "isbn10-" + re.sub(r"[^0-9Xx]", "", book.isbn10)
    digest = hashlib.sha1(book.key.encode("utf-8")).hexdigest()[:16]
    return "key-" + digest


def cover_cache_path(data_dir: Path | str, book: Book) -> Path:
    """Where the PNG thumbnail for ``book`` lives (whether or not it exists yet)."""
    return Path(data_dir) / "covers" / f"{_cover_stem(book)}.png"


def _missing_marker(data_dir: Path | str, book: Book) -> Path:
    return Path(data_dir) / "covers" / f"{_cover_stem(book)}.missing"


def cached_cover(data_dir: Path | str, book: Book) -> Optional[Path]:
    """The cached thumbnail for ``book``, or ``None`` if it has not been fetched."""
    path = cover_cache_path(data_dir, book)
    try:
        if path.is_file() and path.stat().st_size > 0:
            return path
    except OSError:
        pass
    return None


def candidate_cover_urls(book: Book) -> list[str]:
    """Cover URLs to try for ``book``, most specific first (deduplicated)."""
    urls: list[str] = []

    def add(url: str) -> None:
        url = str(url or "").strip()
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        if not url or url in urls:
            return
        if urlparse(url).scheme not in ("http", "https"):
            return
        urls.append(url)

    add(book.cover_url)
    if book.isbn13:
        add(OL_COVER_ISBN_URL.format(isbn=book.isbn13))
    if book.isbn10:
        add(OL_COVER_ISBN_URL.format(isbn=book.isbn10))
    return urls


def _download(url: str, timeout: Any = COVER_TIMEOUT, session: Optional[requests.Session] = None) -> Optional[bytes]:
    """Fetch ``url`` (bounded size). Returns ``None`` on any HTTP/network problem."""
    getter = session or requests
    try:
        resp = getter.get(
            url, timeout=timeout, stream=True, allow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "image/*,*/*;q=0.8"},
        )
    except requests.RequestException as exc:
        log.debug("Cover download failed for %s: %s", url, exc)
        return None
    try:
        if getattr(resp, "status_code", 0) != 200:
            return None
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_COVER_BYTES:
                log.debug("Cover too large, skipping: %s", url)
                return None
            chunks.append(chunk)
        return b"".join(chunks) or None
    except requests.RequestException as exc:
        log.debug("Cover download interrupted for %s: %s", url, exc)
        return None
    finally:
        try:
            resp.close()
        except Exception:  # pragma: no cover - best effort
            pass


def image_to_png_thumbnail(data: bytes, size: tuple[int, int] = THUMB_SIZE) -> Optional[bytes]:
    """Decode image bytes with Pillow and return a PNG thumbnail, or ``None``."""
    try:
        from PIL import Image
    except Exception:  # pragma: no cover - Pillow is a declared dependency
        return None
    if not data:
        return None
    try:
        resample = getattr(Image, "Resampling", Image).LANCZOS
        with Image.open(io.BytesIO(data)) as img:
            if img.width < MIN_COVER_SIDE or img.height < MIN_COVER_SIDE:
                return None  # placeholder / blank image
            img = img.convert("RGB")
            img.thumbnail(size, resample)
            out = io.BytesIO()
            img.save(out, format="PNG", optimize=True)
            return out.getvalue()
    except Exception as exc:  # noqa: BLE001 - any decode error means "no cover"
        log.debug("Could not decode cover image: %s", exc)
        return None


def ensure_cover(
    book: Book,
    data_dir: Path | str,
    *,
    timeout: Any = COVER_TIMEOUT,
    session: Optional[requests.Session] = None,
) -> Optional[Path]:
    """Return the cached cover thumbnail for ``book``, fetching it if needed.

    Results are cached as PNG files under ``<data_dir>/covers``. A book with no
    usable cover gets a small ``.missing`` marker so the app does not re-query
    it on every launch. Never raises.
    """
    existing = cached_cover(data_dir, book)
    if existing is not None:
        return existing

    marker = _missing_marker(data_dir, book)
    try:
        if marker.exists() and (time.time() - marker.stat().st_mtime) < MISSING_RETRY_SECONDS:
            return None
    except OSError:
        pass

    found = False
    for url in candidate_cover_urls(book):
        raw = _download(url, timeout=timeout, session=session)
        if not raw:
            continue
        png = image_to_png_thumbnail(raw)
        if png is None:
            continue
        path = cover_cache_path(data_dir, book)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(png)
            os.replace(tmp, path)
        except OSError as exc:
            log.debug("Could not write cover cache for %s: %s", book.title, exc)
            return None
        found = True
        break

    covers_dir = marker.parent
    try:
        covers_dir.mkdir(parents=True, exist_ok=True)
        if found:
            try:
                marker.unlink()
            except OSError:
                pass
            return cover_cache_path(data_dir, book)
        marker.write_bytes(b"")
    except OSError:
        pass
    return None
