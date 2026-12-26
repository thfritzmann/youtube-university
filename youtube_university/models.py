"""Domain objects: Book, Topic, Video and PlaylistRecord."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional


# ---------------------------------------------------------------------------
# time helpers (all timestamps are UTC ISO-8601 with a trailing Z)
# ---------------------------------------------------------------------------

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: Optional[datetime] = None) -> str:
    dt = dt or utc_now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def format_timestamp(value: Any, local: bool = True) -> str:
    """Human friendly rendering of an ISO timestamp ('—' when missing)."""
    dt = parse_iso(value)
    if dt is None:
        return "—"
    if local:
        dt = dt.astimezone()
    return dt.strftime("%b %d, %Y %H:%M")


def _str_list(values: Any) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        return [values] if values.strip() else []
    return [str(v) for v in values if v is not None and str(v).strip()]


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Book
# ---------------------------------------------------------------------------

@dataclass
class Book:
    isbn13: str = ""
    isbn10: str = ""
    title: str = ""
    subtitle: str = ""
    authors: list[str] = field(default_factory=list)
    publisher: str = ""
    published_year: str = ""
    description: str = ""
    subjects: list[str] = field(default_factory=list)
    page_count: int = 0
    cover_url: str = ""
    info_url: str = ""
    source: str = ""  # "openlibrary", "googlebooks", "combined"
    edition_count: int = 0
    openlibrary_key: str = ""

    @property
    def isbn(self) -> str:
        return self.isbn13 or self.isbn10

    @property
    def key(self) -> str:
        """Stable identity used in the library and playlist records."""
        return self.isbn13 or self.isbn10 or self.title.strip().lower()

    @property
    def display_authors(self) -> str:
        if not self.authors:
            return "Unknown author"
        if len(self.authors) <= 2:
            return ", ".join(self.authors)
        return f"{self.authors[0]} et al."

    def title_with_subtitle(self) -> str:
        if self.subtitle and self.subtitle.lower() not in self.title.lower():
            return f"{self.title}: {self.subtitle}"
        return self.title

    def merge_missing(self, other: "Book") -> "Book":
        """Fill empty fields of this book from ``other`` (this object wins)."""
        for attr in (
            "isbn13", "isbn10", "subtitle", "publisher", "published_year",
            "cover_url", "info_url", "openlibrary_key",
        ):
            if not getattr(self, attr) and getattr(other, attr):
                setattr(self, attr, getattr(other, attr))
        if not self.authors and other.authors:
            self.authors = list(other.authors)
        if not self.page_count and other.page_count:
            self.page_count = other.page_count
        if not self.edition_count and other.edition_count:
            self.edition_count = other.edition_count
        if other.subjects:
            seen = {s.lower() for s in self.subjects}
            for subject in other.subjects:
                if subject.lower() not in seen:
                    self.subjects.append(subject)
                    seen.add(subject.lower())
        if len(other.description) > len(self.description):
            # Keep whichever description is longer; Open Library work
            # descriptions are often richer than Google's blurb.
            self.description = other.description
        sources = {s for s in (self.source, other.source) if s}
        if sources:
            self.source = "combined" if len(sources) > 1 else next(iter(sources))
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "isbn13": self.isbn13,
            "isbn10": self.isbn10,
            "title": self.title,
            "subtitle": self.subtitle,
            "authors": list(self.authors),
            "publisher": self.publisher,
            "published_year": self.published_year,
            "description": self.description,
            "subjects": list(self.subjects),
            "page_count": self.page_count,
            "cover_url": self.cover_url,
            "info_url": self.info_url,
            "source": self.source,
            "edition_count": self.edition_count,
            "openlibrary_key": self.openlibrary_key,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Book":
        data = data or {}
        return cls(
            isbn13=str(data.get("isbn13") or ""),
            isbn10=str(data.get("isbn10") or ""),
            title=str(data.get("title") or ""),
            subtitle=str(data.get("subtitle") or ""),
            authors=_str_list(data.get("authors")),
            publisher=str(data.get("publisher") or ""),
            published_year=str(data.get("published_year") or ""),
            description=str(data.get("description") or ""),
            subjects=_str_list(data.get("subjects")),
            page_count=_int(data.get("page_count")),
            cover_url=str(data.get("cover_url") or ""),
            info_url=str(data.get("info_url") or ""),
            source=str(data.get("source") or ""),
            edition_count=_int(data.get("edition_count")),
            openlibrary_key=str(data.get("openlibrary_key") or ""),
        )


# ---------------------------------------------------------------------------
# Topic
# ---------------------------------------------------------------------------

@dataclass
class Topic:
    name: str
    queries: list[str] = field(default_factory=list)
    weight: float = 1.0
    source: str = ""  # "subject", "title", "concept"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "queries": list(self.queries),
            "weight": self.weight,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Topic":
        data = data or {}
        return cls(
            name=str(data.get("name") or ""),
            queries=_str_list(data.get("queries")),
            weight=_float(data.get("weight"), 1.0),
            source=str(data.get("source") or ""),
        )


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------

@dataclass
class Video:
    video_id: str
    title: str
    channel: str = ""
    channel_id: str = ""
    duration: int = 0  # seconds
    view_count: int = 0
    published: str = ""  # e.g. "4 years ago"
    age_days: float = -1.0  # -1 when unknown
    description: str = ""
    thumbnail: str = ""
    topic: str = ""
    query: str = ""
    score: float = 0.0
    reason: str = ""
    position: int = 0  # 1-based position inside the playlist
    added_at: str = ""
    status: str = "active"  # "active" | "unavailable"
    playlist_item_id: str = ""

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"

    @property
    def duration_text(self) -> str:
        return format_duration(self.duration)

    def to_dict(self) -> dict[str, Any]:
        return {
            "video_id": self.video_id,
            "title": self.title,
            "channel": self.channel,
            "channel_id": self.channel_id,
            "duration": self.duration,
            "view_count": self.view_count,
            "published": self.published,
            "age_days": self.age_days,
            "description": self.description,
            "thumbnail": self.thumbnail,
            "topic": self.topic,
            "query": self.query,
            "score": round(self.score, 3),
            "reason": self.reason,
            "position": self.position,
            "added_at": self.added_at,
            "status": self.status,
            "playlist_item_id": self.playlist_item_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Video":
        data = data or {}
        return cls(
            video_id=str(data.get("video_id") or ""),
            title=str(data.get("title") or ""),
            channel=str(data.get("channel") or ""),
            channel_id=str(data.get("channel_id") or ""),
            duration=_int(data.get("duration")),
            view_count=_int(data.get("view_count")),
            published=str(data.get("published") or ""),
            age_days=_float(data.get("age_days"), -1.0),
            description=str(data.get("description") or ""),
            thumbnail=str(data.get("thumbnail") or ""),
            topic=str(data.get("topic") or ""),
            query=str(data.get("query") or ""),
            score=_float(data.get("score")),
            reason=str(data.get("reason") or ""),
            position=_int(data.get("position")),
            added_at=str(data.get("added_at") or ""),
            status=str(data.get("status") or "active"),
            playlist_item_id=str(data.get("playlist_item_id") or ""),
        )


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds or 0))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


# ---------------------------------------------------------------------------
# PlaylistRecord
# ---------------------------------------------------------------------------

def new_playlist_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class PlaylistRecord:
    id: str = field(default_factory=new_playlist_id)
    name: str = ""
    description: str = ""
    books: list[dict[str, Any]] = field(default_factory=list)
    topics: list[dict[str, Any]] = field(default_factory=list)
    youtube_playlist_id: str = ""
    privacy: str = "unlisted"
    videos: list[dict[str, Any]] = field(default_factory=list)
    settings: dict[str, Any] = field(default_factory=dict)  # build options snapshot
    created_at: str = field(default_factory=iso)
    last_checked_at: str = ""
    last_updated_at: str = ""
    next_update_at: str = field(default_factory=lambda: iso(utc_now() + timedelta(hours=24)))
    auto_update: bool = True
    update_interval_hours: int = 24
    last_update_added: int = 0

    # -- derived helpers ---------------------------------------------------
    @property
    def is_local(self) -> bool:
        return not self.youtube_playlist_id

    @property
    def youtube_url(self) -> str:
        if self.youtube_playlist_id:
            return f"https://www.youtube.com/playlist?list={self.youtube_playlist_id}"
        return ""

    def book_objects(self) -> list[Book]:
        return [Book.from_dict(b) for b in self.books]

    def topic_objects(self) -> list[Topic]:
        return [Topic.from_dict(t) for t in self.topics]

    def video_objects(self) -> list[Video]:
        return [Video.from_dict(v) for v in self.videos]

    def active_videos(self) -> list[Video]:
        return [v for v in self.video_objects() if v.status != "unavailable"]

    def active_count(self) -> int:
        return sum(1 for v in self.videos if v.get("status", "active") != "unavailable")

    def known_video_ids(self) -> set[str]:
        return {str(v.get("video_id")) for v in self.videos if v.get("video_id")}

    def channel_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for v in self.videos:
            if v.get("status", "active") == "unavailable":
                continue
            ch = str(v.get("channel") or "").strip()
            if ch:
                counts[ch] = counts.get(ch, 0) + 1
        return counts

    def next_position(self) -> int:
        positions = [_int(v.get("position")) for v in self.videos]
        return (max(positions) if positions else 0) + 1

    def is_due(self, now: Optional[datetime] = None) -> bool:
        if not self.auto_update:
            return False
        due = parse_iso(self.next_update_at)
        if due is None:
            return True
        return (now or utc_now()) >= due

    def set_next_update(self, base: Optional[datetime] = None) -> None:
        hours = max(1, _int(self.update_interval_hours, 24))
        self.next_update_at = iso((base or utc_now()) + timedelta(hours=hours))

    # -- serialisation -----------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "books": self.books,
            "topics": self.topics,
            "youtube_playlist_id": self.youtube_playlist_id,
            "privacy": self.privacy,
            "videos": self.videos,
            "settings": self.settings,
            "created_at": self.created_at,
            "last_checked_at": self.last_checked_at,
            "last_updated_at": self.last_updated_at,
            "next_update_at": self.next_update_at,
            "auto_update": self.auto_update,
            "update_interval_hours": self.update_interval_hours,
            "last_update_added": self.last_update_added,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "PlaylistRecord":
        data = data or {}
        return cls(
            id=str(data.get("id") or new_playlist_id()),
            name=str(data.get("name") or ""),
            description=str(data.get("description") or ""),
            books=list(data.get("books") or []),
            topics=list(data.get("topics") or []),
            youtube_playlist_id=str(data.get("youtube_playlist_id") or ""),
            privacy=str(data.get("privacy") or "unlisted"),
            videos=list(data.get("videos") or []),
            settings=dict(data.get("settings") or {}),
            created_at=str(data.get("created_at") or iso()),
            last_checked_at=str(data.get("last_checked_at") or ""),
            last_updated_at=str(data.get("last_updated_at") or ""),
            next_update_at=str(data.get("next_update_at") or ""),
            auto_update=bool(data.get("auto_update", True)),
            update_interval_hours=_int(data.get("update_interval_hours"), 24),
            last_update_added=_int(data.get("last_update_added")),
        )


def dedupe_preserve(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        key = str(value).strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(str(value).strip())
    return out
