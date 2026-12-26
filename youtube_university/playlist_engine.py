"""Playlist orchestration: build, update and maintain living playlists.

The engine depends only on small, swappable collaborators:

* :class:`~youtube_university.storage.Storage` - persistence
* :class:`~youtube_university.book_search.BookFinder` - book metadata
* :class:`~youtube_university.youtube_scraper.YouTubeScraper` - video search
* :class:`~youtube_university.youtube_api.YouTubeClient` - YouTube writes

Tests inject fakes for the last three; the GUI/CLI use the real ones.
"""

from __future__ import annotations

import functools
import logging
import threading
from dataclasses import MISSING, asdict, dataclass, field, fields
from datetime import timedelta
from typing import Any, Callable, Optional, Sequence

import requests

from . import telegram
from .book_search import BookFinder
from .curation import select_videos, selection_report
from .models import Book, PlaylistRecord, Topic, Video, iso, utc_now
from .storage import Storage
from .topics import (
    MAX_CUSTOM_TOPICS,
    build_queries,
    extract_topics,
    parse_topic_list,
    plan_summary,
    topics_from_names,
)
from .youtube_api import NotSignedIn, QuotaExceeded, YouTubeClient, YouTubeError
from .youtube_scraper import ScrapeError, YouTubeScraper

log = logging.getLogger(__name__)

#: progress callback signature: ``(stage, message, fraction_0_to_1)``
ProgressFn = Callable[[str, str, float], None]


class EngineError(RuntimeError):
    """Playlist operation could not be completed."""


class CancelledError(EngineError):
    """The user cancelled a long-running operation."""


@dataclass
class BuildOptions:
    videos_per_topic: int = 10
    max_videos: int = 100
    max_topics: int = 5
    queries_per_topic: int = 2
    min_duration_seconds: int = 180
    max_duration_seconds: int = 0
    max_per_channel: int = 2
    min_score: float = 1.0
    privacy: str = "unlisted"
    auto_update: bool = True
    update_interval_hours: int = 24
    max_new_per_update: int = 4
    results_per_query: int = 20
    #: Topics supplied by the user (empty = derive them from the textbooks).
    custom_topics: list[str] = field(default_factory=list)

    @classmethod
    def from_settings(cls, settings: Optional[dict[str, Any]], **overrides: Any) -> "BuildOptions":
        s = settings or {}
        data: dict[str, Any] = {}
        for f in fields(cls):
            if f.name in s:
                value = s[f.name]
            elif f.default is not MISSING:
                value = f.default
            elif f.default_factory is not MISSING:
                value = f.default_factory()
            else:  # pragma: no cover - every field has a default
                continue
            try:
                if f.type in ("int", int):
                    value = int(value)
                elif f.type in ("float", float):
                    value = float(value)
                elif f.type in ("bool", bool):
                    value = bool(value)
                elif f.type in ("list[str]", "list", list):
                    value = parse_topic_list(value)
                else:
                    value = str(value)
            except (TypeError, ValueError):
                value = f.default_factory() if f.default_factory is not MISSING else f.default
            data[f.name] = value
        data.update({k: v for k, v in overrides.items() if v is not None})
        opts = cls(**data)
        opts.videos_per_topic = max(1, min(10, opts.videos_per_topic))
        opts.max_videos = max(1, min(200, opts.max_videos))
        opts.max_topics = max(1, min(8, opts.max_topics))
        opts.queries_per_topic = max(1, min(5, opts.queries_per_topic))
        opts.min_duration_seconds = max(0, min(3600, opts.min_duration_seconds))
        opts.max_duration_seconds = max(0, opts.max_duration_seconds)
        opts.max_per_channel = max(0, min(20, opts.max_per_channel))
        opts.min_score = max(0.0, float(opts.min_score))
        opts.privacy = opts.privacy if opts.privacy in ("private", "unlisted", "public") else "private"
        opts.update_interval_hours = max(1, min(720, opts.update_interval_hours))
        opts.max_new_per_update = max(1, min(25, opts.max_new_per_update))
        opts.results_per_query = max(5, min(20, opts.results_per_query))
        opts.custom_topics = parse_topic_list(opts.custom_topics)[:MAX_CUSTOM_TOPICS]
        return opts

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _noop_progress(stage: str, message: str, fraction: float) -> None:  # pragma: no cover
    return None


def _serialized(method: Callable[..., Any]) -> Callable[..., Any]:
    """Run engine operations one at a time (GUI actions vs. auto-updates)."""

    @functools.wraps(method)
    def wrapper(self: "PlaylistEngine", *args: Any, **kwargs: Any) -> Any:
        with self.op_lock:
            return method(self, *args, **kwargs)

    return wrapper


def check_video_available(video_id: str, timeout: int = 8) -> Optional[bool]:
    """Ask YouTube's oEmbed endpoint whether a video is still public.

    Returns ``True``/``False``, or ``None`` when the check itself failed
    (network hiccup) so callers never remove videos on uncertainty.
    """
    url = "https://www.youtube.com/oembed"
    try:
        resp = requests.get(url, params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"}, timeout=timeout)
    except requests.RequestException:
        return None
    if resp.status_code == 200:
        return True
    if resp.status_code in (401, 403, 404):
        return False
    return None


class PlaylistEngine:
    """Creates playlists from textbooks and keeps them fresh over time."""

    def __init__(
        self,
        storage: Optional[Storage] = None,
        youtube: Optional[YouTubeClient] = None,
        scraper: Optional[YouTubeScraper] = None,
        finder: Optional[BookFinder] = None,
        settings: Optional[dict[str, Any]] = None,
    ):
        self.storage = storage or Storage()
        self.settings: dict[str, Any] = settings if settings is not None else self.storage.load_settings()
        self._youtube = youtube
        self._scraper = scraper
        self._finder = finder
        self._injected = {"youtube": youtube is not None, "scraper": scraper is not None, "finder": finder is not None}
        # Re-entrant lock: only one scrape/publish operation drives Chrome at a time.
        self.op_lock = threading.RLock()

    # ------------------------------------------------------------------
    # collaborators (created lazily so CLI/tests stay light)
    # ------------------------------------------------------------------
    @property
    def youtube(self) -> YouTubeClient:
        if self._youtube is None:
            self._youtube = YouTubeClient(data_dir=self.storage.data_dir, settings=self.settings)
        return self._youtube

    @property
    def scraper(self) -> YouTubeScraper:
        if self._scraper is None:
            self._scraper = YouTubeScraper(
                headless=bool(self.settings.get("headless", True)),
                page_timeout=int(self.settings.get("scrape_timeout_seconds", 40)),
                results_per_query=int(self.settings.get("results_per_query", 20)),
            )
        return self._scraper

    @property
    def finder(self) -> BookFinder:
        if self._finder is None:
            self._finder = BookFinder(settings=self.settings)
        return self._finder

    def apply_settings(self, settings: dict[str, Any]) -> None:
        """Adopt new settings; recreates auto-created collaborators."""
        self.settings = dict(settings)
        if not self._injected["finder"]:
            self._finder = None
        if not self._injected["scraper"]:
            self._scraper = None
        if not self._injected["youtube"]:
            self._youtube = None

    def close(self) -> None:
        """Release the headless browser if the engine created the scraper."""
        if self._scraper is not None and not self._injected["scraper"]:
            try:
                self._scraper.close()
            except Exception:  # pragma: no cover
                pass
            self._scraper = None

    # ------------------------------------------------------------------
    # small helpers
    # ------------------------------------------------------------------
    def _emit(self, progress: ProgressFn, stage: str, message: str, fraction: float) -> None:
        log.info("[%s %3.0f%%] %s", stage, fraction * 100, message)
        try:
            progress(stage, message, max(0.0, min(1.0, fraction)))
        except Exception:  # a broken callback must not abort the build
            log.exception("Progress callback raised")

    @staticmethod
    def _check_cancel(cancel: Optional[threading.Event]) -> None:
        if cancel is not None and cancel.is_set():
            raise CancelledError("Operation cancelled.")

    def _require_playlist(self, playlist_id: str) -> PlaylistRecord:
        record = self.storage.get_playlist(playlist_id)
        if record is None:
            raise EngineError(f"Playlist {playlist_id} was not found.")
        return record

    def _options_for(self, record: PlaylistRecord) -> BuildOptions:
        stored = record.settings or {}
        overrides: dict[str, Any] = {}
        for name in (
            "videos_per_topic", "max_videos", "max_topics", "queries_per_topic",
            "min_duration_seconds", "max_duration_seconds", "max_per_channel", "min_score",
            "custom_topics",
        ):
            if name in stored and stored[name] not in (None, ""):
                overrides[name] = stored[name]
        return BuildOptions.from_settings(self.settings, **overrides)

    def _collect_candidates(
        self,
        topics: Sequence[Topic],
        queries_per_topic: Optional[int],
        limit: int,
        progress: ProgressFn,
        cancel: Optional[threading.Event],
        start_fraction: float,
        end_fraction: float,
    ) -> tuple[dict[str, list[Video]], list[str]]:
        plan: list[tuple[Topic, str]] = []
        seen_queries: set[str] = set()
        for topic in topics:
            queries = list(topic.queries)
            if queries_per_topic is not None:
                queries = queries[: max(1, queries_per_topic)]
            if not queries:
                queries = build_queries(topic.name, queries_per_topic or 2)
            for query in queries:
                key = query.strip().lower()
                if not key or key in seen_queries:
                    continue
                seen_queries.add(key)
                plan.append((topic, query))

        candidates: dict[str, list[Video]] = {t.name: [] for t in topics}
        errors: list[str] = []
        total = max(1, len(plan))
        for idx, (topic, query) in enumerate(plan):
            self._check_cancel(cancel)
            fraction = start_fraction + (end_fraction - start_fraction) * (idx / total)
            self._emit(progress, "search", f'Searching YouTube: "{query}"  ({idx + 1}/{total})', fraction)
            try:
                videos = self.scraper.search(query, limit=limit)
            except ScrapeError as exc:
                errors.append(f"{query}: {exc}")
                log.warning("Search failed for %r: %s", query, exc)
                continue
            candidates[topic.name].extend(videos)
        return candidates, errors

    def _compose_description(self, books: Sequence[Book], topics: Sequence[Topic]) -> str:
        if books:
            lines = ["Auto-curated by YouTube University from:"]
            for book in books:
                bits = [book.title_with_subtitle()]
                if book.authors:
                    bits.append(f"by {book.display_authors}")
                year = f" ({book.published_year})" if book.published_year else ""
                isbn = f" · ISBN {book.isbn}" if book.isbn else ""
                lines.append(f"• {bits[0]} — {bits[1]}{year}{isbn}" if len(bits) > 1 else f"• {bits[0]}{year}{isbn}")
        else:
            # Topic-only playlist: no textbook was selected.
            lines = ["Auto-curated by YouTube University from a custom list of topics."]
        if topics:
            lines.append("")
            lines.append(f"Topics covered: {plan_summary(topics)}.")
        lines.append("")
        lines.append("New videos are added automatically as they are published.")
        return "\n".join(lines)[:5000]

    def _record_video(self, video: Video, position: int, added_iso: str) -> dict[str, Any]:
        video.position = position
        video.added_at = added_iso
        video.status = "active"
        return video.to_dict()

    def _reconcile_yt_items(self, playlist_id: str) -> dict[str, str]:
        """Map video_id -> playlist item id for what is actually on YouTube."""
        try:
            items = self.youtube.list_playlist_items(playlist_id)
        except YouTubeError as exc:
            log.warning("Could not reconcile playlist items: %s", exc)
            return {}
        return {item["video_id"]: item["item_id"] for item in items if item.get("video_id")}

    # ------------------------------------------------------------------
    # create
    # ------------------------------------------------------------------
    @_serialized
    def create_playlist(
        self,
        name: str,
        books: Sequence[Book | dict[str, Any]],
        options: Optional[BuildOptions] = None,
        publish: bool = True,
        description: str = "",
        on_progress: Optional[ProgressFn] = None,
        cancel: Optional[threading.Event] = None,
    ) -> PlaylistRecord:
        """Create a playlist covering ``books`` and/or the user's own topics.

        A textbook is optional when ``options.custom_topics`` supplies at least
        one topic: the playlist is built from those topics alone.
        """
        progress = on_progress or _noop_progress
        name = " ".join(str(name or "").split())
        if not name:
            raise EngineError("Please give the playlist a name.")
        opts = options or BuildOptions.from_settings(self.settings)
        book_list = [Book.from_dict(b.to_dict() if isinstance(b, Book) else b) for b in (books or [])]
        if not book_list and not opts.custom_topics:
            raise EngineError("Select at least one textbook or enter at least one topic first.")
        self._check_cancel(cancel)

        # 1) enrich metadata -------------------------------------------------
        if book_list:
            self._emit(progress, "books", "Enriching textbook metadata…", 0.02)
            enriched: list[Book] = []
            total_books = max(1, len(book_list))
            for idx, book in enumerate(book_list):
                self._check_cancel(cancel)
                enriched.append(self.finder.enrich(book))
                self._emit(progress, "books", f"Prepared: {book.title}", 0.02 + 0.08 * ((idx + 1) / total_books))
            book_list = enriched

        # 2) topics ------------------------------------------------------------
        if opts.custom_topics:
            # The user supplied their own topics: use them instead of deriving
            # topics from the textbook metadata.
            topics = topics_from_names(opts.custom_topics, queries_per_topic=opts.queries_per_topic)
            self._emit(progress, "topics", f"Using your topics: {plan_summary(topics)}", 0.11)
        else:
            topics = extract_topics(book_list, max_topics=opts.max_topics, queries_per_topic=opts.queries_per_topic)
            self._emit(progress, "topics", f"Topics: {plan_summary(topics)}", 0.11)

        # 3) search YouTube ------------------------------------------------------
        candidates, errors = self._collect_candidates(
            topics, opts.queries_per_topic, opts.results_per_query, progress, cancel, 0.12, 0.74
        )
        self._check_cancel(cancel)
        if not any(candidates.values()):
            detail = errors[0] if errors else "no results returned"
            raise EngineError(f"YouTube search returned no videos ({detail}).")

        # 4) curate ---------------------------------------------------------------
        self._emit(progress, "rank", "Scoring and selecting videos…", 0.76)
        selected = select_videos(
            candidates,
            topics,
            per_topic=opts.videos_per_topic,
            max_total=opts.max_videos,
            max_per_channel=opts.max_per_channel,
            min_duration=opts.min_duration_seconds,
            max_duration=opts.max_duration_seconds,
            min_score=opts.min_score,
            extra_terms=[b.title for b in book_list],
        )
        if not selected:
            raise EngineError(
                "No suitable videos were found. Try lowering the minimum duration in Settings, "
                "or use more specific topics (or another textbook)."
            )
        self._emit(progress, "rank", selection_report(selected, topics), 0.79)

        final_description = (" ".join(str(description or "").split()) + "\n\n" if description else "") + self._compose_description(book_list, topics)

        # 5) publish ---------------------------------------------------------------
        now = utc_now()
        now_iso = iso(now)
        yt_id = ""
        if publish:
            if not self.youtube.is_signed_in():
                raise NotSignedIn(
                    "You are not signed in to Google. Sign in to publish the playlist to YouTube, "
                    "or create it locally instead."
                )
            self._emit(progress, "publish", "Creating playlist on YouTube…", 0.82)
            yt_id = self.youtube.create_playlist(name, final_description, opts.privacy)
            self._emit(progress, "publish", f"Adding {len(selected)} videos to YouTube…", 0.85)
            try:
                added, failed = self.youtube.add_videos(yt_id, [v.video_id for v in selected])
                if failed and not added:
                    # Nothing made it onto YouTube: report it like a failed publish
                    # instead of saving an empty "successful" playlist.
                    raise YouTubeError(str(failed[0].get("error") or "No videos could be added."))
            except YouTubeError as exc:
                # Partial failure: keep the record consistent with YouTube.
                present = self._reconcile_yt_items(yt_id)
                kept = [v for v in selected if v.video_id in present]
                for v in kept:
                    v.playlist_item_id = present[v.video_id]
                record = self._build_record(
                    name, final_description, book_list, topics, opts, kept, yt_id, now, now_iso
                )
                self.storage.save_playlist(record)
                raise EngineError(
                    f"Playlist was created on YouTube but only {len(kept)} of {len(selected)} videos "
                    f"could be added: {exc}"
                ) from exc
            item_map = {entry["video_id"]: entry["item_id"] for entry in added}
            failed_ids = {entry["video_id"] for entry in failed}
            dropped = [v for v in selected if v.video_id in failed_ids]
            for v in dropped:
                log.info("Skipping unavailable video %s (%s)", v.video_id, v.title)
            selected = [v for v in selected if v.video_id not in failed_ids]
            for v in selected:
                v.playlist_item_id = item_map.get(v.video_id, "")

        # Every textbook used for a playlist is saved to the library (local or
        # published playlists alike) so it shows up in the Library gallery.
        for book in book_list:
            try:
                self.storage.add_book(book)
            except Exception:  # pragma: no cover - library is best effort
                log.debug("Could not store book in library", exc_info=True)

        record = self._build_record(name, final_description, book_list, topics, opts, selected, yt_id, now, now_iso)
        self.storage.save_playlist(record)
        where = "on YouTube" if yt_id else "locally"
        self._emit(progress, "done", f"Playlist “{record.name}” created {where} with {len(selected)} videos.", 1.0)
        self._notify_added(record, selected, created=True)
        return record

    def _notify_added(self, record: PlaylistRecord, videos: Sequence[Video], *, created: bool = False) -> None:
        """Best-effort Telegram notification about videos that were just added."""
        if not videos:
            return
        try:
            telegram.notify_playlist_update(self.settings, record, videos, created=created)
        except Exception:  # noqa: BLE001 - notifications must never break playlist writes
            log.warning("Telegram notification failed", exc_info=True)

    def _build_record(
        self,
        name: str,
        description: str,
        books: Sequence[Book],
        topics: Sequence[Topic],
        opts: BuildOptions,
        selected: Sequence[Video],
        yt_id: str,
        now: Any,
        now_iso: str,
    ) -> PlaylistRecord:
        record = PlaylistRecord(
            name=name,
            description=description,
            books=[b.to_dict() for b in books],
            topics=[t.to_dict() for t in topics],
            youtube_playlist_id=yt_id,
            privacy=opts.privacy,
            videos=[self._record_video(v, pos, now_iso) for pos, v in enumerate(selected, 1)],
            settings=opts.to_dict(),
            created_at=now_iso,
            last_checked_at=now_iso,
            last_updated_at=now_iso,
            auto_update=bool(opts.auto_update),
            update_interval_hours=opts.update_interval_hours,
            last_update_added=0,
        )
        record.set_next_update(now)
        return record

    # ------------------------------------------------------------------
    # update
    # ------------------------------------------------------------------
    @_serialized
    def check_for_updates(
        self,
        playlist_id: str,
        apply: bool = False,
        max_new: Optional[int] = None,
        on_progress: Optional[ProgressFn] = None,
        cancel: Optional[threading.Event] = None,
    ) -> list[Video]:
        """Find new videos for a playlist; ``apply=True`` appends them.

        When ``apply`` is False nothing is written - useful for a preview.
        """
        progress = on_progress or _noop_progress
        record = self._require_playlist(playlist_id)
        self._check_cancel(cancel)
        opts = self._options_for(record)
        topics = record.topic_objects()
        if not topics:
            topics = extract_topics(record.book_objects(), max_topics=opts.max_topics, queries_per_topic=opts.queries_per_topic)
        batch = int(max_new or record.settings.get("max_new_per_update") or opts.max_new_per_update)
        batch = max(1, min(25, batch))

        self._emit(progress, "topics", f"Checking “{record.name}” for new videos…", 0.03)
        candidates, errors = self._collect_candidates(topics, None, opts.results_per_query, progress, cancel, 0.05, 0.72)
        self._check_cancel(cancel)
        if errors and not any(candidates.values()):
            # Every search failed - that is an error, not "no new videos".
            raise EngineError(
                f"YouTube search failed for every query ({len(errors)} error(s)): {errors[0]}"
            )

        self._emit(progress, "rank", "Scoring new candidates…", 0.75)
        # Known locally + whatever is actually on YouTube (guards against a
        # previous update that failed halfway and left the two out of sync).
        exclude_ids = record.known_video_ids()
        if record.youtube_playlist_id and self.youtube.is_signed_in():
            try:
                remote = self.youtube.list_playlist_items(record.youtube_playlist_id)
                exclude_ids |= {item["video_id"] for item in remote if item.get("video_id")}
            except YouTubeError as exc:
                log.info("Could not list YouTube playlist items for reconciliation: %s", exc)
        selected = select_videos(
            candidates,
            topics,
            per_topic=max(1, opts.videos_per_topic),
            max_total=batch,
            max_per_channel=opts.max_per_channel,
            min_duration=opts.min_duration_seconds,
            max_duration=opts.max_duration_seconds,
            min_score=opts.min_score,
            exclude_ids=exclude_ids,
            existing_channel_counts=record.channel_counts(),
            extra_terms=[b.title for b in record.book_objects()],
        )
        if not selected:
            self._emit(progress, "rank", "No new videos matched the quality bar.", 0.85)

        now = utc_now()
        now_iso = iso(now)
        added_count = 0

        if apply:
            yt_failures: list[dict[str, str]] = []
            if record.youtube_playlist_id:
                if not self.youtube.is_signed_in():
                    raise NotSignedIn(
                        f"“{record.name}” lives on YouTube - sign in to add new videos to it."
                    )
                self._emit(progress, "publish", f"Adding {len(selected)} new videos to YouTube…", 0.86)
                added_entries, yt_failures = self.youtube.add_videos(
                    record.youtube_playlist_id, [v.video_id for v in selected]
                )
                for failure in yt_failures:
                    log.warning(
                        "Could not add video %s to “%s”: %s",
                        failure.get("video_id"), record.name, failure.get("error"),
                    )
                item_map = {entry["video_id"]: entry["item_id"] for entry in added_entries}
                selected = [v for v in selected if v.video_id in item_map]
                for v in selected:
                    v.playlist_item_id = item_map[v.video_id]
            next_pos = record.next_position()
            for video in selected:
                record.videos.append(self._record_video(video, next_pos, now_iso))
                next_pos += 1
            added_count = len(selected)
            record.last_checked_at = now_iso
            if added_count:
                record.last_updated_at = now_iso
            record.last_update_added = added_count
            record.set_next_update(now)
            self.storage.save_playlist(record)
            if added_count:
                self._notify_added(record, selected, created=False)

        where = "to YouTube" if record.youtube_playlist_id else "to the local playlist"
        if apply:
            message = (
                f"Added {added_count} new video{'s' if added_count != 1 else ''} {where}."
                if added_count
                else "No new videos found this time."
            )
        else:
            verb = "Found" if selected else "No"
            message = (
                f"{verb} {len(selected)} new video{'s' if len(selected) != 1 else ''} for “{record.name}”."
                if selected
                else f"No new videos for “{record.name}” right now."
            )
        self._emit(progress, "done", message, 1.0)
        return selected

    def update_playlist(
        self,
        playlist_id: str,
        max_new: Optional[int] = None,
        on_progress: Optional[ProgressFn] = None,
        cancel: Optional[threading.Event] = None,
    ) -> list[Video]:
        """Search for fresh videos for one playlist and append the best ones."""
        return self.check_for_updates(playlist_id, apply=True, max_new=max_new, on_progress=on_progress, cancel=cancel)

    def update_all(
        self,
        only_due: bool = True,
        on_progress: Optional[ProgressFn] = None,
        cancel: Optional[threading.Event] = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Update every playlist (optionally only those whose timer is due)."""
        report: dict[str, list[dict[str, Any]]] = {"updated": [], "skipped": [], "errors": []}
        records = self.storage.list_playlists()
        for idx, record in enumerate(records):
            if cancel is not None and cancel.is_set():
                break
            if only_due and not record.is_due():
                report["skipped"].append({
                    "id": record.id, "name": record.name,
                    "reason": "not due" if record.auto_update else "auto-update off",
                })
                continue
            self._emit(on_progress or _noop_progress, "update", f"Updating “{record.name}” ({idx + 1}/{len(records)})…", idx / max(1, len(records)))
            try:
                new_videos = self.update_playlist(record.id, on_progress=on_progress, cancel=cancel)
                report["updated"].append({"id": record.id, "name": record.name, "added": len(new_videos)})
            except CancelledError:
                raise
            except Exception as exc:  # keep going with the other playlists
                log.warning("Update failed for %s: %s", record.name, exc)
                fresh = self.storage.get_playlist(record.id)
                if fresh is not None:
                    fresh.last_checked_at = iso()
                    fresh.set_next_update()
                    self.storage.save_playlist(fresh)
                report["errors"].append({"id": record.id, "name": record.name, "error": str(exc)})
        return report

    # ------------------------------------------------------------------
    # export / prune / toggle / delete
    # ------------------------------------------------------------------
    @_serialized
    def export_local_playlist(self, playlist_id: str, on_progress: Optional[ProgressFn] = None) -> PlaylistRecord:
        """Publish a local-only playlist to the signed-in YouTube account."""
        progress = on_progress or _noop_progress
        record = self._require_playlist(playlist_id)
        if record.youtube_playlist_id:
            raise EngineError(f"“{record.name}” is already on YouTube.")
        if not self.youtube.is_signed_in():
            raise NotSignedIn("Sign in with Google first to export this playlist.")
        active = record.active_videos()
        self._emit(progress, "publish", "Creating playlist on YouTube…", 0.1)
        yt_id = self.youtube.create_playlist(record.name, record.description, record.privacy or "unlisted")
        try:
            self._emit(progress, "publish", f"Uploading {len(active)} videos…", 0.3)
            added, _failed = self.youtube.add_videos(yt_id, [v.video_id for v in active])
        except YouTubeError as exc:
            present = self._reconcile_yt_items(yt_id)
            record.youtube_playlist_id = yt_id
            for entry in record.videos:
                entry["playlist_item_id"] = present.get(str(entry.get("video_id")), "")
            self.storage.save_playlist(record)
            raise EngineError(f"Playlist was created on YouTube but uploading stopped early: {exc}") from exc
        item_map = {entry["video_id"]: entry["item_id"] for entry in added}
        for entry in record.videos:
            entry["playlist_item_id"] = item_map.get(str(entry.get("video_id")), "")
        record.youtube_playlist_id = yt_id
        record.last_updated_at = iso()
        self.storage.save_playlist(record)
        self._emit(progress, "done", f"“{record.name}” is now on YouTube.", 1.0)
        return record

    @_serialized
    def prune_unavailable(self, playlist_id: str, on_progress: Optional[ProgressFn] = None) -> int:
        """Mark videos that YouTube no longer serves and remove them from the playlist."""
        progress = on_progress or _noop_progress
        record = self._require_playlist(playlist_id)
        entries = [entry for entry in record.videos if entry.get("status", "active") != "unavailable"]
        removed = 0
        total = max(1, len(entries))
        yt_items: Optional[dict[str, str]] = None
        for idx, entry in enumerate(entries):
            self._emit(progress, "prune", f"Checking video {idx + 1}/{len(entries)}…", idx / total * 0.9)
            video_id = str(entry.get("video_id") or "")
            if not video_id:
                continue
            available = check_video_available(video_id)
            if available is not False:
                continue
            entry["status"] = "unavailable"
            removed += 1
            if record.youtube_playlist_id and self.youtube.is_signed_in():
                item_id = str(entry.get("playlist_item_id") or "")
                if not item_id:
                    if yt_items is None:
                        yt_items = self._reconcile_yt_items(record.youtube_playlist_id)
                    item_id = yt_items.get(video_id, "")
                if item_id:
                    try:
                        self.youtube.delete_playlist_item(item_id)
                        entry["playlist_item_id"] = ""
                    except YouTubeError as exc:
                        log.warning("Could not remove unavailable video %s from YouTube: %s", video_id, exc)
        record.last_checked_at = iso()
        self.storage.save_playlist(record)
        self._emit(progress, "done", f"Removed {removed} unavailable video{'s' if removed != 1 else ''}.", 1.0)
        return removed

    def set_auto_update(self, playlist_id: str, enabled: bool) -> PlaylistRecord:
        record = self._require_playlist(playlist_id)
        record.auto_update = bool(enabled)
        if record.auto_update:
            record.set_next_update()
        self.storage.save_playlist(record)
        return record

    def delete_playlist(self, playlist_id: str, delete_from_youtube: bool = False) -> None:
        record = self._require_playlist(playlist_id)
        if delete_from_youtube and record.youtube_playlist_id:
            if not self.youtube.is_signed_in():
                raise NotSignedIn("Sign in with Google to delete the YouTube playlist too.")
            self.youtube.delete_playlist(record.youtube_playlist_id)
        self.storage.delete_playlist(playlist_id)
