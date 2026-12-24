"""Textbook discovery and metadata enrichment.

Sources, in order of preference:

1. **Open Library** JSON API (search, ISBN lookup, work/edition records) -
   free, no key required, generous limits.
2. **Google Books API** - used when a key is configured or the anonymous
   quota still has room; rate limiting (HTTP 429) silently puts it in a
   cool-down rather than failing the search.
3. **Headless Chrome page parsing** - when the APIs come up empty, the Open
   Library search page and the Google Books "about" page are fetched through
   the shared headless Chrome session and parsed with BeautifulSoup.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Optional
from urllib.parse import quote_plus, unquote, unquote_plus

import requests
from bs4 import BeautifulSoup

from . import config
from .isbn import clean_isbn, isbn13_to_10, normalize_isbn
from .models import Book
from .topics import topic_tokens

log = logging.getLogger(__name__)

USER_AGENT = "YouTubeUniversity/1.0 (textbook playlist builder; educational use)"
REQUEST_TIMEOUT = 20

OPENLIBRARY_BASE = "https://openlibrary.org"
OL_SEARCH_URL = OPENLIBRARY_BASE + "/search.json"
OL_ISBN_URL = OPENLIBRARY_BASE + "/isbn/{isbn}.json"
OL_WORK_URL = OPENLIBRARY_BASE + "{key}.json"
OL_EDITIONS_URL = OPENLIBRARY_BASE + "{key}/editions.json"
OL_COVER_ID_URL = "https://covers.openlibrary.org/b/id/{cover_id}-M.jpg"
OL_COVER_ISBN_URL = "https://covers.openlibrary.org/b/isbn/{isbn}-M.jpg"
OL_SEARCH_FIELDS = (
    "key,title,subtitle,author_name,first_publish_year,isbn,cover_i,subject,"
    "number_of_pages_median,edition_count,publisher,language"
)

GOOGLE_BOOKS_API_URL = "https://www.googleapis.com/books/v1/volumes"
GOOGLE_BOOKS_WEB_ISBN_URL = "https://books.google.com/books?vid=ISBN{isbn}"


class BookSearchError(RuntimeError):
    """A textbook source could not be queried."""


class RateLimited(BookSearchError):
    """The source answered HTTP 429 / quota exceeded."""


def _make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
    })
    return session


# ---------------------------------------------------------------------------
# Parsing / normalisation helpers (pure functions, unit-tested)
# ---------------------------------------------------------------------------

def _clean_text(value: Any) -> str:
    text = str(value or "")
    text = text.replace("\r", " ").replace("\n", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _description_text(value: Any) -> str:
    if isinstance(value, dict):
        return _clean_text(value.get("value", ""))
    return _clean_text(value)


def _first(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return _clean_text(value[0]) if value else ""
    return _clean_text(value)


def _year_from_date(value: Any) -> str:
    match = re.search(r"\b(1[5-9]\d{2}|20\d{2})\b", str(value or ""))
    return match.group(1) if match else ""


def pick_isbns(values: Any) -> tuple[str, str]:
    """Choose the best ``(isbn13, isbn10)`` pair from a messy list of ISBN strings."""
    if isinstance(values, str):
        values = [values]
    valid13: list[str] = []
    for raw in values or []:
        isbn13, _ = normalize_isbn(str(raw))
        if isbn13 and isbn13 not in valid13:
            valid13.append(isbn13)
    if not valid13:
        return "", ""
    # Prefer 978-prefixed ISBN-13s: they always have an ISBN-10 twin.
    valid13.sort(key=lambda x: (not x.startswith("978"),))
    isbn13 = valid13[0]
    return isbn13, isbn13_to_10(isbn13)


def rank_books(books: list[Book], query: str) -> list[Book]:
    """Order search results by relevance plus textbook-likeness signals."""
    q = _clean_text(query)
    q_low = q.lower()
    q_tokens = topic_tokens(q)

    def score(book: Book) -> float:
        title_low = book.title_with_subtitle().lower()
        s = 0.0
        if q_tokens:
            overlap = len(q_tokens & topic_tokens(title_low))
            s += 3.0 * overlap / len(q_tokens)
            if q_low and q_low in title_low:
                s += 1.5
        if book.isbn13:
            s += 0.6
        elif book.isbn10:
            s += 0.2
        if book.subjects:
            s += min(len(book.subjects), 12) * 0.06
        if book.page_count >= 200:
            s += 0.4
        elif book.page_count > 0:
            s += 0.1
        if book.edition_count >= 3:
            s += 0.25
        if any("textbook" in sub.lower() for sub in book.subjects):
            s += 0.7
        if book.description:
            s += 0.2
        return s

    return sorted(books, key=lambda b: (-score(b), b.title.lower()))


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def book_title_key(book: Book) -> str:
    """Identity key for books without ISBNs: title + first author.

    Generic titles such as "Organic Chemistry" are shared by many different
    textbooks, so the author must be part of the key.
    """
    author = _norm_key(book.authors[0]) if book.authors else ""
    return f"t:{_norm_key(book.title)}|{author}"


def dedupe_books(books: list[Book]) -> list[Book]:
    """Merge duplicates by ISBN or (title + author), keeping the richest record."""
    merged: list[Book] = []
    index: dict[str, Book] = {}
    for book in books:
        if not book.title:
            continue
        # Both ISBN forms are indexed so an ISBN-13 record and an ISBN-10 record
        # for the same book match each other.
        n13, n10 = normalize_isbn(book.isbn13 or book.isbn10)
        keys = [k for k in (
            n13 and f"13:{n13}",
            n10 and f"10:{n10}",
            book_title_key(book),
        ) if k]
        existing = next((index[k] for k in keys if k in index), None)
        if existing is None:
            merged.append(book)
            for k in keys:
                index[k] = book
        else:
            # Keep the earlier (usually better ranked) object but fill gaps.
            existing.merge_missing(book)
            for k in keys:
                index.setdefault(k, existing)
    return merged


def parse_openlibrary_search_page(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """Parse the HTML of ``openlibrary.org/search`` into lightweight dicts."""
    items: list[dict[str, Any]] = []
    for li in soup.select("li.searchResultItem"):
        link = li.select_one("a.results") or li.select_one("a[href^='/works/']")
        if link is None:
            continue
        href = link.get("href") or ""
        work = re.search(r"/works/(OL\w+W)", href)
        if not work:
            continue
        decoded = unquote(href)
        edition = re.search(r"key:(/books/OL\w+M)", decoded)
        title = _clean_text(link.get_text(" ", strip=True)).strip(" .;")
        authors = [
            _clean_text(a.get_text(" ", strip=True))
            for a in li.select("span.bookauthor a")
            if a.get_text(strip=True)
        ]
        stats_el = li.select_one(".resultStats")
        stats = _clean_text(stats_el.get_text(" ", strip=True)) if stats_el else ""
        img = li.select_one("img[src*='covers.openlibrary.org']")
        cover = ""
        if img is not None:
            src = img.get("src") or ""
            cover = ("https:" + src) if src.startswith("//") else src
        items.append({
            "work_key": f"/works/{work.group(1)}",
            "edition_key": edition.group(1) if edition else "",
            "title": title,
            "authors": authors,
            "year": _year_from_date(stats),
            "cover_url": cover,
        })
    return items


def parse_google_books_page(soup: BeautifulSoup, isbn: str = "") -> Optional[Book]:
    """Extract book metadata from a ``books.google.com/books?vid=ISBN...`` page."""
    def meta(name: str) -> str:
        for attr in ("property", "name"):
            tag = soup.find("meta", attrs={attr: name})
            if tag and tag.get("content"):
                return _clean_text(tag.get("content"))
        return ""

    title = meta("og:title") or meta("title")
    if not title:
        return None
    description = meta("og:description") or meta("description")
    cover_url = meta("og:image")
    info_url = meta("og:url")

    # Work on a copy so the caller's soup keeps its <script> tags.
    clean_soup = BeautifulSoup(str(soup), "html.parser")
    for tag in clean_soup(["script", "style", "noscript"]):
        tag.decompose()

    subjects: list[str] = []
    for anchor in clean_soup.find_all("a", href=True):
        match = re.search(r"subject:%22([^\"&]+)%22", anchor["href"])
        if match:
            subject = _clean_text(unquote_plus(match.group(1)))
            if subject and subject not in subjects:
                subjects.append(subject)
    text = _clean_text(clean_soup.get_text(" ", strip=True))
    if not subjects:
        blob = re.search(r"\bSubjects\s+(.+?)\s+Export Citation", text)
        if blob:
            for part in re.split(r"\s*(?:›|/)\s*", blob.group(1)):
                subject = _clean_text(part)
                if subject and subject not in subjects and len(subject) <= 60:
                    subjects.append(subject)

    isbns: list[str] = []
    match = re.search(r"\bISBN\s+((?:[\dXx-]+\s*,\s*)*[\dXx-]+)", text)
    if match:
        isbns = re.findall(r"[\dXx-]{10,17}", match.group(1))
    if isbn:
        isbns.append(isbn)
    isbn13, isbn10 = pick_isbns(isbns)

    page_count = 0
    match = re.search(r"\bLength\s+(\d+)\s+pages", text)
    if match:
        page_count = int(match.group(1))

    publisher, year = "", ""
    match = re.search(r"\bPublisher\s+(.+?),\s*(\d{4})\b", text)
    if match:
        publisher, year = _clean_text(match.group(1)), match.group(2)
    if not year:
        match = re.search(r"\b(?:Published|Publish Date)\D{0,12}(\d{4})\b", text)
        if match:
            year = match.group(1)

    return Book(
        isbn13=isbn13,
        isbn10=isbn10,
        title=title,
        description=description,
        subjects=subjects,
        page_count=page_count,
        publisher=publisher,
        published_year=year,
        cover_url=cover_url,
        info_url=info_url,
        source="googlebooks",
    )


# ---------------------------------------------------------------------------
# BookFinder
# ---------------------------------------------------------------------------

class BookFinder:
    """Searches textbooks and resolves full metadata by ISBN."""

    def __init__(self, settings: Optional[dict[str, Any]] = None, session: Optional[requests.Session] = None):
        self.settings = dict(settings) if settings is not None else config.load_settings()
        self.session = session or _make_session()
        self._google_cooldown_until = 0.0
        self._isbn_cache: dict[str, Book] = {}

    # -- HTTP helpers ------------------------------------------------------
    def _get(self, url: str, params: Optional[dict[str, Any]] = None, **kwargs: Any) -> Optional[requests.Response]:
        timeout = kwargs.pop("timeout", REQUEST_TIMEOUT)
        attempts = kwargs.pop("attempts", 2)
        last_error: Optional[Exception] = None
        for attempt in range(max(1, attempts)):
            try:
                resp = self.session.get(url, params=params, timeout=timeout, **kwargs)
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(0.5 * (attempt + 1))
                continue
            if resp.status_code == 429:
                raise RateLimited(f"{url} answered HTTP 429 (rate limited / quota exceeded)")
            if resp.status_code >= 500:
                last_error = BookSearchError(f"{url} answered HTTP {resp.status_code}")
                time.sleep(0.5 * (attempt + 1))
                continue
            if resp.status_code == 404:
                return None
            if resp.status_code >= 400:
                raise BookSearchError(f"{url} answered HTTP {resp.status_code}")
            return resp
        raise BookSearchError(f"Request to {url} failed: {last_error}")

    def _get_json(self, url: str, params: Optional[dict[str, Any]] = None, **kwargs: Any) -> Any:
        resp = self._get(url, params=params, **kwargs)
        if resp is None:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise BookSearchError(f"{url} did not return JSON") from exc

    # -- Open Library API --------------------------------------------------
    def _search_openlibrary(self, query: str, limit: int) -> list[Book]:
        params = {"q": query, "limit": max(1, min(int(limit), 50)), "fields": OL_SEARCH_FIELDS}
        data = self._get_json(OL_SEARCH_URL, params=params)
        docs = (data or {}).get("docs") or []
        books: list[Book] = []
        for doc in docs:
            book = self._book_from_ol_doc(doc)
            if book is not None:
                books.append(book)
        return books

    def _book_from_ol_doc(self, doc: dict[str, Any]) -> Optional[Book]:
        title = _clean_text(doc.get("title"))
        if not title:
            return None
        isbn13, isbn10 = pick_isbns(doc.get("isbn") or [])
        cover_id = doc.get("cover_i")
        if cover_id:
            cover_url = OL_COVER_ID_URL.format(cover_id=cover_id)
        elif isbn13:
            cover_url = OL_COVER_ISBN_URL.format(isbn=isbn13)
        else:
            cover_url = ""
        key = str(doc.get("key") or "")
        return Book(
            isbn13=isbn13,
            isbn10=isbn10,
            title=title,
            subtitle=_clean_text(doc.get("subtitle")),
            authors=[_clean_text(a) for a in (doc.get("author_name") or []) if _clean_text(a)][:6],
            publisher=_first(doc.get("publisher")),
            published_year=str(doc.get("first_publish_year") or _year_from_date((doc.get("publish_year") or [""])[0])),
            subjects=[_clean_text(s) for s in (doc.get("subject") or []) if _clean_text(s)],
            page_count=int(doc.get("number_of_pages_median") or 0),
            cover_url=cover_url,
            info_url=f"{OPENLIBRARY_BASE}{key}" if key.startswith("/") else "",
            source="openlibrary",
            edition_count=int(doc.get("edition_count") or 0),
            openlibrary_key=key,
        )

    def _book_from_ol_edition(self, edition: dict[str, Any], isbn_hint: str = "") -> Book:
        authors = [
            _clean_text(a.get("name"))
            for a in (edition.get("authors") or [])
            if isinstance(a, dict) and _clean_text(a.get("name"))
        ]
        isbns = list(edition.get("isbn_13") or []) + list(edition.get("isbn_10") or [])
        if isbn_hint:
            isbns.append(isbn_hint)
        isbn13, isbn10 = pick_isbns(isbns)
        subjects: list[str] = []
        for subject in edition.get("subjects") or []:
            text = _clean_text(subject.get("name") if isinstance(subject, dict) else subject)
            if text and text not in subjects:
                subjects.append(text)
        key = str(edition.get("key") or "")
        covers = edition.get("covers") or []
        cover_url = OL_COVER_ID_URL.format(cover_id=covers[0]) if covers and covers[0] else (
            OL_COVER_ISBN_URL.format(isbn=isbn13) if isbn13 else ""
        )
        return Book(
            isbn13=isbn13,
            isbn10=isbn10,
            title=_clean_text(edition.get("title")),
            subtitle=_clean_text(edition.get("subtitle")),
            authors=authors,
            publisher=_first(edition.get("publishers")),
            published_year=_year_from_date(edition.get("publish_date")),
            description=_description_text(edition.get("description")),
            subjects=subjects,
            page_count=int(edition.get("number_of_pages") or 0),
            cover_url=cover_url,
            info_url=f"{OPENLIBRARY_BASE}{key}" if key.startswith("/") else "",
            source="openlibrary",
            openlibrary_key=key,
        )

    def _openlibrary_by_isbn(self, isbn: str) -> Optional[Book]:
        try:
            edition = self._get_json(OL_ISBN_URL.format(isbn=isbn))
        except RateLimited:
            raise
        except BookSearchError:
            return None
        if not isinstance(edition, dict) or not edition.get("title"):
            return None
        book = self._book_from_ol_edition(edition, isbn_hint=isbn)
        works = edition.get("works") or []
        if works and isinstance(works[0], dict) and works[0].get("key"):
            try:
                work = self._get_json(OL_WORK_URL.format(key=works[0]["key"]))
            except BookSearchError:
                work = None
            if isinstance(work, dict):
                work_subjects = []
                for subject in work.get("subjects") or []:
                    text = _clean_text(subject)
                    if text and text not in work_subjects:
                        work_subjects.append(text)
                work_book = Book(
                    description=_description_text(work.get("description")),
                    subjects=work_subjects,
                    cover_url=OL_COVER_ID_URL.format(cover_id=(work.get("covers") or [0])[0])
                    if work.get("covers") and work["covers"][0] else "",
                    source="openlibrary",
                    openlibrary_key=str(works[0]["key"]),
                )
                book.merge_missing(work_book)
                book.openlibrary_key = str(edition.get("key") or book.openlibrary_key)
        return book

    def _book_from_openlibrary_work(
        self,
        work_key: str,
        edition_key: str = "",
        title_hint: str = "",
        authors: Optional[list[str]] = None,
        year_hint: str = "",
        cover_hint: str = "",
    ) -> Optional[Book]:
        """Build a Book from a work key (used by the HTML-search fallback)."""
        try:
            work = self._get_json(OL_WORK_URL.format(key=work_key), attempts=1)
        except BookSearchError:
            work = None
        edition: Optional[dict[str, Any]] = None
        if edition_key:
            try:
                edition = self._get_json(OL_WORK_URL.format(key=edition_key), attempts=1)
            except BookSearchError:
                edition = None

        book: Optional[Book] = None
        if isinstance(edition, dict) and edition.get("title"):
            book = self._book_from_ol_edition(edition)

        if book is None or not (book.isbn13 or book.isbn10):
            # Pick ISBNs from the work's editions listing.
            try:
                listing = self._get_json(
                    OL_EDITIONS_URL, params={"limit": 20, "fields": "key,title,isbn_13,isbn_10,publish_date,number_of_pages,publishers,covers,subjects,languages"}, attempts=1
                )
            except BookSearchError:
                listing = None
            entries = (listing or {}).get("entries") or []
            isbn_pool: list[str] = []
            for entry in entries:
                isbn_pool += list(entry.get("isbn_13") or []) + list(entry.get("isbn_10") or [])
            isbn13, isbn10 = pick_isbns(isbn_pool)
            if book is None:
                book = Book(title="", isbn13=isbn13, isbn10=isbn10, source="openlibrary")
            else:
                book.isbn13 = book.isbn13 or isbn13
                book.isbn10 = book.isbn10 or isbn10
            if entries and not book.page_count:
                for entry in entries:
                    if entry.get("number_of_pages"):
                        book.page_count = int(entry["number_of_pages"])
                        break
            if entries and not book.publisher:
                for entry in entries:
                    publishers = entry.get("publishers") or []
                    if publishers:
                        book.publisher = _clean_text(publishers[0])
                        break
            if entries and not book.published_year:
                for entry in entries:
                    y = _year_from_date(entry.get("publish_date"))
                    if y:
                        book.published_year = y
                        break

        if isinstance(work, dict):
            subjects: list[str] = []
            for subject in work.get("subjects") or []:
                text = _clean_text(subject)
                if text and text not in subjects:
                    subjects.append(text)
            work_book = Book(
                title=_clean_text(work.get("title")),
                description=_description_text(work.get("description")),
                subjects=subjects,
                source="openlibrary",
            )
            book.merge_missing(work_book)

        book.title = book.title or _clean_text(title_hint).strip(" .;")
        if not book.authors and authors:
            book.authors = list(authors)
        if not book.published_year and year_hint:
            book.published_year = year_hint
        if not book.cover_url and cover_hint:
            book.cover_url = cover_hint
        if not book.cover_url and book.isbn13:
            book.cover_url = OL_COVER_ISBN_URL.format(isbn=book.isbn13)
        if not book.info_url:
            book.info_url = f"{OPENLIBRARY_BASE}{work_key}"
        book.openlibrary_key = book.openlibrary_key or work_key
        book.edition_count = book.edition_count or 0
        return book if book.title else None

    # -- Google Books API --------------------------------------------------
    def _google_available(self) -> bool:
        return time.time() >= self._google_cooldown_until

    def _google_params(self, extra: dict[str, Any]) -> dict[str, Any]:
        params = dict(extra)
        key = config.google_books_api_key(self.settings)
        if key:
            params["key"] = key
        return params

    def _google_call(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            data = self._get_json(GOOGLE_BOOKS_API_URL, params=self._google_params(params), attempts=1)
            return data if isinstance(data, dict) else {}
        except RateLimited:
            # Back off for a while; the anonymous quota is per-project and shared.
            self._google_cooldown_until = time.time() + 1800
            log.info("Google Books API rate limited; cooling down for 30 minutes")
            return {}

    def _search_googlebooks(self, query: str, limit: int) -> list[Book]:
        if not self._google_available():
            return []
        data = self._google_call({"q": query, "maxResults": max(1, min(int(limit), 40))})
        books: list[Book] = []
        for item in data.get("items") or []:
            info = item.get("volumeInfo") or {}
            book = self._book_from_gb_volume(info)
            if book is not None:
                books.append(book)
        return books

    def _book_from_gb_volume(self, info: dict[str, Any]) -> Optional[Book]:
        title = _clean_text(info.get("title"))
        if not title:
            return None
        ids = [str(i.get("identifier") or "") for i in (info.get("industryIdentifiers") or []) if isinstance(i, dict)]
        isbn13, isbn10 = pick_isbns(ids)
        image = (info.get("imageLinks") or {}).get("thumbnail") or (info.get("imageLinks") or {}).get("smallThumbnail") or ""
        image = str(image).replace("http://", "https://")
        return Book(
            isbn13=isbn13,
            isbn10=isbn10,
            title=title,
            subtitle=_clean_text(info.get("subtitle")),
            authors=[_clean_text(a) for a in (info.get("authors") or []) if _clean_text(a)],
            publisher=_clean_text(info.get("publisher")),
            published_year=_year_from_date(info.get("publishedDate")),
            description=_clean_text(info.get("description")),
            subjects=[_clean_text(c) for c in (info.get("categories") or []) if _clean_text(c)],
            page_count=int(info.get("pageCount") or 0),
            cover_url=image,
            info_url=str(info.get("canonicalVolumeLink") or info.get("infoLink") or ""),
            source="googlebooks",
            edition_count=0,
        )

    # -- headless Chrome page scrapers --------------------------------------
    def _browser(self) -> Any:
        from . import browser as browser_mod

        return browser_mod.get_browser(
            headless=bool(self.settings.get("headless", True)),
            page_timeout=int(self.settings.get("scrape_timeout_seconds", 40)),
        )

    def _scrape_google_books_page(self, isbn: str) -> Optional[Book]:
        from .browser import BrowserError

        try:
            soup = self._browser().get_soup(GOOGLE_BOOKS_WEB_ISBN_URL.format(isbn=isbn), wait_for="meta[property='og:title']")
        except BrowserError as exc:
            log.warning("Google Books page scrape failed: %s", exc)
            return None
        return parse_google_books_page(soup, isbn=isbn)

    def _scrape_openlibrary_page(self, query: str, limit: int = 12) -> list[Book]:
        from .browser import BrowserError

        url = f"{OPENLIBRARY_BASE}/search?q={quote_plus(query)}"
        try:
            soup = self._browser().get_soup(url, wait_for="li.searchResultItem", wait_timeout=12)
        except BrowserError as exc:
            log.warning("Open Library page scrape failed: %s", exc)
            return []
        books: list[Book] = []
        for item in parse_openlibrary_search_page(soup)[: max(1, min(limit, 10))]:
            try:
                book = self._book_from_openlibrary_work(
                    item["work_key"],
                    item.get("edition_key", ""),
                    title_hint=item.get("title", ""),
                    authors=item.get("authors") or [],
                    year_hint=item.get("year", ""),
                    cover_hint=item.get("cover_url", ""),
                )
            except BookSearchError as exc:
                log.debug("Skipping work %s: %s", item.get("work_key"), exc)
                continue
            if book is not None:
                books.append(book)
        return books

    # -- public API --------------------------------------------------------
    def search(self, query: str, limit: int = 20, allow_web_fallback: bool = True) -> list[Book]:
        """Search textbooks for a free-text topic or an ISBN."""
        query = _clean_text(query)
        if not query:
            return []
        limit = max(1, min(int(limit or 20), 50))

        # A typed ISBN goes straight to the ISBN resolver.
        if normalize_isbn(clean_isbn(query)) != ("", ""):
            book = self.lookup_isbn(query, allow_web_fallback=allow_web_fallback)
            return [book] if book is not None else []

        books: list[Book] = []
        errors: list[str] = []

        try:
            books.extend(self._search_openlibrary(query, limit))
        except BookSearchError as exc:
            errors.append(f"Open Library: {exc}")
            log.info("Open Library search failed: %s", exc)

        try:
            books.extend(self._search_googlebooks(query, min(limit, 20)))
        except BookSearchError as exc:
            errors.append(f"Google Books: {exc}")
            log.info("Google Books search failed: %s", exc)

        if not books and allow_web_fallback:
            try:
                books.extend(self._scrape_openlibrary_page(query, limit))
            except Exception as exc:  # browser problems should not crash the UI
                errors.append(f"Open Library page: {exc}")
                log.info("Open Library page scrape failed: %s", exc)

        if not books:
            detail = "; ".join(errors) if errors else "no matches"
            log.info("No books found for %r (%s)", query, detail)
            return []

        books = dedupe_books(books)
        books = rank_books(books, query)
        return books[:limit]

    def lookup_isbn(self, isbn: str, allow_web_fallback: bool = True) -> Optional[Book]:
        """Resolve full metadata for an ISBN using every available source."""
        isbn13, isbn10 = normalize_isbn(isbn)
        if not (isbn13 or isbn10):
            return None
        lookup_key = isbn13 or isbn10
        cached = self._isbn_cache.get(lookup_key)
        if cached is not None:
            return Book.from_dict(cached.to_dict())

        result: Optional[Book] = None

        def merge(candidate: Optional[Book]) -> None:
            nonlocal result
            if candidate is None:
                return
            if result is None:
                result = candidate
            else:
                result.merge_missing(candidate)

        # 1) Open Library (edition + work)
        try:
            merge(self._openlibrary_by_isbn(lookup_key))
        except BookSearchError as exc:
            log.info("Open Library ISBN lookup failed for %s: %s", lookup_key, exc)

        # 2) Google Books API
        if self._google_available():
            data = self._google_call({"q": f"isbn:{lookup_key}"})
            for item in data.get("items") or []:
                merge(self._book_from_gb_volume(item.get("volumeInfo") or {}))
                break

        # 3) Google Books web page via headless Chrome when metadata is thin
        thin = result is None or not result.description or not result.subjects
        if allow_web_fallback and thin:
            try:
                merge(self._scrape_google_books_page(lookup_key))
            except Exception as exc:
                log.info("Google Books page scrape failed for %s: %s", lookup_key, exc)

        if result is None:
            return None

        result.isbn13 = result.isbn13 or isbn13
        result.isbn10 = result.isbn10 or isbn10
        if not result.info_url:
            result.info_url = f"{OPENLIBRARY_BASE}/isbn/{lookup_key}"
        if not result.cover_url and result.isbn13:
            result.cover_url = OL_COVER_ISBN_URL.format(isbn=result.isbn13)
        self._isbn_cache[lookup_key] = Book.from_dict(result.to_dict())
        return result

    def enrich(self, book: Book) -> Book:
        """Return a copy of ``book`` with description/subjects/pages filled in."""
        enriched = Book.from_dict(book.to_dict())
        lookup_key = enriched.isbn13 or enriched.isbn10
        if lookup_key:
            try:
                full = self.lookup_isbn(lookup_key)
            except BookSearchError as exc:
                log.info("Enrichment failed for %s: %s", lookup_key, exc)
                full = None
            if full is not None:
                merged = Book.from_dict(full.to_dict())
                merged.merge_missing(enriched)
                # The searched record's title/authors are usually the better
                # display choice; keep them but take the richer metadata.
                if enriched.title:
                    merged.title = enriched.title
                merged.subtitle = enriched.subtitle or merged.subtitle
                if enriched.authors:
                    merged.authors = list(enriched.authors)
                if enriched.cover_url:
                    merged.cover_url = enriched.cover_url
                return merged
        return enriched
