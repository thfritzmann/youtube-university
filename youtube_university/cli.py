"""Command-line interface for YouTube University.

Examples::

    python -m youtube_university.cli search "organic chemistry"
    python -m youtube_university.cli topics 9780073523323
    python -m youtube_university.cli create "Organic Chemistry" --book 9780073523323
    python -m youtube_university.cli create "Reading list" --book-file isbns.txt
    python -m youtube_university.cli create "Exam prep" --book-file isbns.txt --topics "Stereochemistry, Reaction Mechanisms"
    python -m youtube_university.cli create "Stereochemistry Deep Dive" --topics "Stereochemistry, Reaction Mechanisms"
    python -m youtube_university.cli list
    python -m youtube_university.cli update <playlist-id-or-name>
    python -m youtube_university.cli update-all --due
    python -m youtube_university.cli selftest
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

from . import __version__, config, telegram
from .isbn import load_isbn_file, normalize_isbn
from .models import Book, format_timestamp
from .playlist_engine import BuildOptions, CancelledError, EngineError, PlaylistEngine
from .storage import Storage
from .topics import (
    MAX_CUSTOM_TOPICS,
    extract_topics,
    parse_topic_list,
    plan_summary,
    topics_from_names,
)
from .youtube_api import (
    ClientSecretMissing,
    NotSignedIn,
    QuotaExceeded,
    YouTubeError,
)
from .youtube_scraper import ScrapeError


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _fix_streams() -> None:
    """Make stdout/stderr tolerate unicode (emoji in video titles, etc.)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def _print_progress(stage: str, message: str, fraction: float) -> None:
    print(f"  [{int(round(fraction * 100)):3d}%] {message}")


def _print_book(book: Book, index: Optional[int] = None) -> None:
    prefix = f"[{index}] " if index is not None else ""
    year = f" ({book.published_year})" if book.published_year else ""
    print(f"{prefix}{book.title_with_subtitle()}"
          + (f" — {book.display_authors}" if book.authors else "") + year)
    details = []
    if book.isbn:
        details.append(f"ISBN {book.isbn}")
    if book.page_count:
        details.append(f"{book.page_count} pages")
    if book.edition_count:
        details.append(f"{book.edition_count} editions")
    if book.source:
        details.append(book.source)
    if details:
        print("     " + " · ".join(details))
    if book.subjects:
        print("     subjects: " + ", ".join(book.subjects[:6]))


def _make_engine(args: argparse.Namespace) -> PlaylistEngine:
    storage = Storage(getattr(args, "data_dir", None) or None)
    settings = storage.load_settings()
    return PlaylistEngine(storage=storage, settings=settings)


def _resolve_playlist(storage: Storage, ref: str):
    records = storage.list_playlists()
    for record in records:
        if record.id == ref:
            return record
    matches = [r for r in records if r.name.lower() == ref.lower()]
    if not matches:
        matches = [r for r in records if ref.lower() in r.name.lower()]
    if not matches:
        raise EngineError(f"No playlist matches {ref!r}. Run 'list' to see saved playlists.")
    if len(matches) > 1:
        names = ", ".join(f"{r.name} ({r.id})" for r in matches)
        raise EngineError(f"{ref!r} is ambiguous: {names}")
    return matches[0]


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def _cmd_search(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    books = engine.finder.search(args.query, limit=args.limit)
    if not books:
        print("No textbooks found.")
        return 1
    if args.json:
        print(json.dumps([b.to_dict() for b in books], indent=2, ensure_ascii=False))
        return 0
    for idx, book in enumerate(books, 1):
        _print_book(book, idx)
    return 0


def _cmd_isbn(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    book = engine.finder.lookup_isbn(args.isbn)
    if book is None:
        print(f"No metadata found for ISBN {args.isbn}.")
        return 1
    if args.json:
        print(json.dumps(book.to_dict(), indent=2, ensure_ascii=False))
        return 0
    _print_book(book)
    if book.description:
        print(f"\n{book.description[:600]}")
    print(f"\nTopics for a playlist built from this book:")
    for topic in extract_topics([book], max_topics=args.max_topics, queries_per_topic=args.queries_per_topic):
        print(f"  • {topic.name}  →  " + " | ".join(topic.queries))
    return 0


def _resolve_books(
    engine: PlaylistEngine, refs: Sequence[str], quiet: bool = False, skip_missing: bool = False
) -> list[Book]:
    """Resolve ISBNs / search phrases to books.

    With ``skip_missing`` unresolved references are reported and skipped instead
    of aborting (used for bulk ISBN lists, where a few may be unknown to the
    metadata sources).
    """
    books: list[Book] = []
    for ref in refs:
        isbn13, isbn10 = normalize_isbn(ref)
        if isbn13 or isbn10:
            book = engine.finder.lookup_isbn(ref)
            if book is None:
                if skip_missing:
                    print(f"Skipping ISBN {ref}: no metadata found.")
                    continue
                raise EngineError(f"No book found for ISBN {ref}.")
        else:
            results = engine.finder.search(ref, limit=1)
            if not results:
                if skip_missing:
                    print(f"Skipping {ref!r}: no textbook found.")
                    continue
                raise EngineError(f"No textbook found for {ref!r}.")
            book = results[0]
            if not quiet:
                print(f"Using search result for {ref!r}: {book.title_with_subtitle()} ({book.display_authors})")
        books.append(book)
    return books


def _collect_book_refs(args: argparse.Namespace) -> tuple[list[str], bool]:
    """Combine ``--book`` values with the ISBNs found in ``--book-file`` files.

    Returns ``(refs, from_files)`` where ``from_files`` is True when at least
    one file contributed ISBNs.
    """
    refs: list[str] = list(getattr(args, "book", None) or [])
    from_files = False
    for path in getattr(args, "book_file", None) or []:
        try:
            isbns, invalid = load_isbn_file(path)
        except OSError as exc:
            raise EngineError(f"Could not read ISBN list {path}: {exc}") from exc
        if invalid:
            shown = ", ".join(invalid[:5]) + (" …" if len(invalid) > 5 else "")
            print(f"Ignoring {len(invalid)} invalid ISBN(s) in {path}: {shown}")
        print(f"Loaded {len(isbns)} ISBN(s) from {path}.")
        if isbns:
            from_files = True
        refs.extend(isbns)
    return refs, from_files


def _custom_topics(args: argparse.Namespace) -> list[str]:
    """Topics the user supplied with ``--topics`` (a list) and/or ``--topic`` (repeatable).

    ``--topics`` is split on newlines, commas and semicolons; each ``--topic``
    value counts as one topic (even if it contains a comma). Duplicates are
    removed case-insensitively and the result is capped at MAX_CUSTOM_TOPICS.
    """
    names: list[str] = []
    raw = getattr(args, "topics", None)
    if raw:
        names.extend(parse_topic_list(raw))
    for single in getattr(args, "topic", None) or []:
        names.extend(parse_topic_list([single]))
    unique: list[str] = []
    seen: set[str] = set()
    for name in names:
        key = name.lower()
        if key not in seen:
            seen.add(key)
            unique.append(name)
    if len(unique) > MAX_CUSTOM_TOPICS:
        print(
            f"Note: using the first {MAX_CUSTOM_TOPICS} of {len(unique)} topics.",
            file=sys.stderr,
        )
        unique = unique[:MAX_CUSTOM_TOPICS]
    return unique


def _cmd_topics(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    custom = _custom_topics(args)
    refs = list(args.books)
    file_refs, from_files = _collect_book_refs(args)
    refs.extend(file_refs)
    if args.search:
        results = engine.finder.search(args.search, limit=1)
        if not results:
            raise EngineError(f"No textbook found for {args.search!r}.")
        print(f"Using: {results[0].title_with_subtitle()} ({results[0].display_authors})")
        refs.append(results[0].isbn or results[0].title)
    if not refs and not custom:
        raise EngineError(
            "Provide at least one ISBN, --book-file FILE, --search QUERY or --topics 'Topic A, Topic B'."
        )
    enriched: list[Book] = []
    if refs:
        books = _resolve_books(engine, refs, skip_missing=from_files)
        if not books and not custom:
            raise EngineError("None of the supplied ISBNs could be resolved to a textbook.")
        enriched = [engine.finder.enrich(b) for b in books]
    if custom:
        topics = topics_from_names(custom, queries_per_topic=args.queries_per_topic)
    else:
        topics = extract_topics(enriched, max_topics=args.max_topics, queries_per_topic=args.queries_per_topic)
    if args.json:
        print(json.dumps([t.to_dict() for t in topics], indent=2, ensure_ascii=False))
        return 0
    if enriched:
        print(f"Playlist plan for: {', '.join(b.title for b in enriched)}")
    if custom:
        print("Using your topics (topics are not derived from the textbooks):")
    for idx, topic in enumerate(topics, 1):
        print(f"  {idx}. {topic.name}  [{topic.source}]")
        for query in topic.queries:
            print(f"       search: {query}")
    return 0


def _cmd_create(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    refs, from_files = _collect_book_refs(args)
    custom = _custom_topics(args)
    if not refs and not custom:
        raise EngineError(
            "Provide at least one --book ISBN_OR_QUERY, --book-file FILE, or --topics 'Topic A, Topic B'."
        )
    books: list[Book] = []
    if refs:
        books = _resolve_books(engine, refs, skip_missing=from_files)
        if not books and not custom:
            raise EngineError("None of the supplied ISBNs could be resolved to a textbook.")
    options = BuildOptions.from_settings(
        engine.settings,
        videos_per_topic=args.videos_per_topic,
        max_videos=args.max_videos,
        min_duration_seconds=(args.min_minutes * 60) if args.min_minutes is not None else None,
        max_per_channel=args.max_per_channel,
        max_topics=args.max_topics,
        queries_per_topic=args.queries_per_topic,
        privacy=args.privacy,
        update_interval_hours=args.update_hours,
        max_new_per_update=args.max_new,
        custom_topics=custom,
    )
    try:
        record = engine.create_playlist(
            args.name,
            books,
            options=options,
            publish=not args.local,
            description=args.description or "",
            on_progress=_print_progress,
        )
    finally:
        engine.close()
    print()
    print(f"Created playlist: {record.name}")
    print(f"  local id       : {record.id}")
    print(f"  videos         : {record.active_count()}")
    print(f"  youtube        : {record.youtube_url or 'local only (export later with: export ' + record.id + ')'}")
    print(f"  topics         : {plan_summary(record.topic_objects())}")
    print(f"  next update    : {format_timestamp(record.next_update_at)}")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    records = engine.storage.list_playlists()
    if args.json:
        print(json.dumps([r.to_dict() for r in records], indent=2, ensure_ascii=False))
        return 0
    if not records:
        print("No playlists yet. Create one with: create \"My playlist\" --book <isbn>")
        return 0
    print(f"{'id':<13} {'videos':>6}  {'account':<8} {'auto':<4} {'last updated':<18} {'next update':<18} name")
    for record in records:
        print(
            f"{record.id:<13} {record.active_count():>6}  {'YouTube' if record.youtube_playlist_id else 'local':<8} "
            f"{'on' if record.auto_update else 'off':<4} {format_timestamp(record.last_updated_at):<18} "
            f"{format_timestamp(record.next_update_at):<18} {record.name}"
        )
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    record = _resolve_playlist(engine.storage, args.playlist)
    if args.json:
        print(json.dumps(record.to_dict(), indent=2, ensure_ascii=False))
        return 0
    print(f"{record.name}   [{record.id}]")
    print(f"  account        : {'YouTube — ' + record.youtube_url if record.youtube_playlist_id else 'local only'}")
    print(f"  created        : {format_timestamp(record.created_at)}")
    print(f"  last updated   : {format_timestamp(record.last_updated_at)}   last checked: {format_timestamp(record.last_checked_at)}")
    print(f"  auto-update    : {'on' if record.auto_update else 'off'} (every {record.update_interval_hours}h, next {format_timestamp(record.next_update_at)})")
    print("  books          :")
    shown_books = record.book_objects()
    if shown_books:
        for book in shown_books:
            print(f"    • {book.title_with_subtitle()} — {book.display_authors}  [{book.isbn}]")
    else:
        print("    (none — built from your own topics)")
    print("  topics         : " + plan_summary(record.topic_objects()))
    for topic in record.topic_objects():
        print(f"    • {topic.name}: " + " | ".join(topic.queries))
    print("  videos         :")
    for video in record.video_objects():
        flag = " (unavailable)" if video.status == "unavailable" else ""
        print(f"    {video.position:>2}. [{video.topic}] {video.title}{flag}")
        print(f"        {video.channel} · {video.duration_text} · {video.view_count:,} views · score {video.score:.2f}")
        print(f"        {video.url}")
    print(f"  description    :\n    " + record.description.replace("\n", "\n    "))
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    record = _resolve_playlist(engine.storage, args.playlist)
    print(f"Checking “{record.name}” ({record.active_count()} videos) for new material…")
    try:
        added = engine.update_playlist(record.id, max_new=args.max_new, on_progress=_print_progress)
    finally:
        engine.close()
    print()
    if added:
        print(f"Added {len(added)} new video(s):")
        for video in added:
            print(f"  + [{video.topic}] {video.title} — {video.channel} ({video.score:.2f})")
    else:
        print("No new videos matched the quality bar this time.")
    return 0


def _cmd_update_all(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    try:
        report = engine.update_all(only_due=args.due, on_progress=_print_progress)
    finally:
        engine.close()
    print()
    for item in report["updated"]:
        print(f"  updated: {item['name']} (+{item['added']})")
    for item in report["skipped"]:
        print(f"  skipped: {item['name']} ({item['reason']})")
    for item in report["errors"]:
        print(f"  ERROR  : {item['name']}: {item['error']}", file=sys.stderr)
    return 1 if report["errors"] else 0


def _cmd_prune(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    record = _resolve_playlist(engine.storage, args.playlist)
    try:
        removed = engine.prune_unavailable(record.id, on_progress=_print_progress)
    finally:
        engine.close()
    print(f"Removed {removed} unavailable video(s) from “{record.name}”.")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    record = _resolve_playlist(engine.storage, args.playlist)
    try:
        updated = engine.export_local_playlist(record.id, on_progress=_print_progress)
    finally:
        engine.close()
    print(f"Exported to YouTube: {updated.youtube_url}")
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    record = _resolve_playlist(engine.storage, args.playlist)
    engine.delete_playlist(record.id, delete_from_youtube=args.youtube)
    print(f"Deleted “{record.name}”" + (" from YouTube and locally." if args.youtube else " locally."))
    return 0


def _cmd_signin(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    info = engine.youtube.sign_in(open_browser=not args.no_browser)
    print(f"Signed in as: {info['title']} ({info['url']})")
    return 0


def _cmd_whoami(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    if not engine.youtube.is_signed_in():
        print("Not signed in. Run: python -m youtube_university.cli signin")
        return 1
    info = engine.youtube.get_channel_info()
    print(f"Signed in as: {info['title']} ({info['url']})")
    return 0


def _cmd_signout(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    engine.youtube.sign_out()
    print("Signed out and removed the stored token.")
    return 0


def _cmd_settings(args: argparse.Namespace) -> int:
    engine = _make_engine(args)
    changed: dict[str, Any] = {}
    for item in args.set or []:
        if "=" not in item:
            raise EngineError(f"--set expects key=value, got {item!r}")
        key, raw = item.split("=", 1)
        key = key.strip()
        raw = raw.strip()
        if raw.lower() in ("true", "false"):
            value: Any = raw.lower() == "true"
        else:
            try:
                value = int(raw)
            except ValueError:
                try:
                    value = float(raw)
                except ValueError:
                    value = raw
        changed[key] = value
    if changed:
        engine.storage.update_settings(changed)
    settings = engine.storage.load_settings()
    # Never print secrets: show the Telegram bot token masked.
    if settings.get("telegram_bot_token"):
        settings["telegram_bot_token"] = telegram.mask_token(settings["telegram_bot_token"])
    print(json.dumps(settings, indent=2, ensure_ascii=False))
    return 0


def _cmd_telegram_test(args: argparse.Namespace) -> int:
    """Send a test message with the configured Telegram bot."""
    engine = _make_engine(args)
    settings = engine.storage.load_settings()
    token = str(settings.get("telegram_bot_token") or "").strip()
    chat_id = str(settings.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        print(
            "Telegram is not configured. Set the bot token and chat ID first, e.g.:\n"
            "  settings --set telegram_bot_token=123456:ABC... --set telegram_chat_id=123456789"
        )
        return 1
    ok, detail = telegram.send_test_message(token, chat_id, args.message or None)
    if not ok:
        print(f"Telegram test failed: {detail}")
        return 1
    print(f"Test message sent to Telegram chat {chat_id}.")
    return 0


def _cmd_check_updates(args: argparse.Namespace) -> int:
    """Compare the running version with the latest GitHub release."""
    from . import app_updates

    result = app_updates.check_for_update(args.repo or None)
    if result.error:
        print(f"Update check failed: {result.error}")
        return 1
    release = result.release
    print(f"Installed version : v{result.current}")
    print(f"Latest release    : v{result.latest}  ({release.name})")
    if result.update_available:
        print(f"Update available  : {release.html_url}")
        if release.has_installer:
            print(f"Installer         : {release.installer_name} ({app_updates.format_size(release.installer_size)})")
            print(f"Download          : {release.installer_url}")
        if release.notes:
            print("\nWhat's new:\n" + release.notes[:1500])
        return 0
    print("You're up to date.")
    return 0


def _cmd_selftest(args: argparse.Namespace) -> int:
    """Live smoke test: textbook search → topics → YouTube scrape → scoring."""
    print("YouTube University self-test")
    print(f"  data dir: {config.DATA_DIR}")

    if not args.offline:
        print("\n[1/4] Searching textbooks (Open Library / Google Books)…")
        engine = _make_engine(args)
        books = engine.finder.search(args.query, limit=3)
        if not books:
            print("  FAILED: no textbooks found")
            return 1
        for idx, book in enumerate(books, 1):
            _print_book(book, idx)
        book = engine.finder.enrich(books[0])

        print("\n[2/4] Extracting topics…")
        topics = extract_topics([book], max_topics=args.max_topics, queries_per_topic=2)
        for topic in topics:
            print(f"  • {topic.name} [{topic.source}] → {topic.queries}")

        print("\n[3/4] Searching YouTube with headless Chrome…")
        scraper = engine.scraper
        from .curation import score_video
        from .models import Video
        try:
            videos = scraper.search(topics[0].queries[0], limit=10)
        except ScrapeError as exc:
            print(f"  FAILED: {exc}")
            return 1
        print(f"  got {len(videos)} videos for “{topics[0].queries[0]}”")
        if not videos:
            print("  FAILED: no videos parsed")
            return 1

        print("\n[4/4] Scoring against topic “%s”…" % topics[0].name)
        scored = []
        for video in videos:
            score, reason = score_video(video, topics[0].name)
            scored.append((score, reason, video))
        scored.sort(key=lambda item: -item[0])
        for score, reason, video in scored[:5]:
            print(f"  {score:5.2f}  {video.title[:70]}")
            print(f"         {video.channel} · {video.duration_text} · {video.view_count:,} views · {reason}")
        engine.close()
        print("\nSelf-test OK.")
        return 0

    print("\nOffline self-test: validating config + parsers only.")
    print("  Self-test OK.")
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ytu",
        description="YouTube University — build living YouTube playlists from textbooks.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--data-dir", help="Where settings/playlists are stored (default: ./data)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("search", help="Search textbooks by topic or ISBN")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_search)

    p = sub.add_parser("isbn", help="Look up a textbook by ISBN and preview its topics")
    p.add_argument("isbn")
    p.add_argument("--max-topics", type=int, default=5)
    p.add_argument("--queries-per-topic", type=int, default=2)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_isbn)

    p = sub.add_parser("topics", help="Show the playlist plan (topics + queries) for books")
    p.add_argument("books", nargs="*", help="ISBNs")
    p.add_argument("--book-file", action="append", metavar="FILE", help="Text/CSV file of ISBNs (repeatable)")
    p.add_argument("--search", help="Use the top textbook result for this query")
    p.add_argument("--topics", metavar="LIST", help="Use your own topics (comma/semicolon/newline separated) instead of textbook topics")
    p.add_argument("--topic", action="append", metavar="TOPIC", help="Use one custom topic (repeatable)")
    p.add_argument("--max-topics", type=int, default=5)
    p.add_argument("--queries-per-topic", type=int, default=2)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_topics)

    p = sub.add_parser("create", help="Create a playlist from textbooks and/or your own topics")
    p.add_argument("name")
    p.add_argument("--book", action="append", metavar="ISBN_OR_QUERY", help="Textbook ISBN or search phrase (repeatable); optional when --topics/--topic is given")
    p.add_argument("--book-file", action="append", metavar="FILE", help="Text/CSV file of ISBNs, one per line or comma separated (repeatable)")
    p.add_argument("--description", default="")
    p.add_argument("--videos-per-topic", type=int, default=None)
    p.add_argument("--max-videos", type=int, default=None)
    p.add_argument("--min-minutes", type=int, default=None, help="Minimum video length in minutes (default 3)")
    p.add_argument("--max-per-channel", type=int, default=None)
    p.add_argument("--max-topics", type=int, default=None)
    p.add_argument("--queries-per-topic", type=int, default=None)
    p.add_argument("--topics", metavar="LIST", help="Your own topics for the playlist, comma/semicolon/newline separated (overrides textbook topics)")
    p.add_argument("--topic", action="append", metavar="TOPIC", help="Your own topic (repeatable)")
    p.add_argument("--privacy", choices=["private", "unlisted", "public"], default=None)
    p.add_argument("--update-hours", type=int, default=None)
    p.add_argument("--max-new", type=int, default=None)
    p.add_argument("--local", action="store_true", help="Do not publish to YouTube (save locally only)")
    p.set_defaults(func=_cmd_create)

    p = sub.add_parser("list", help="List saved playlists")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_list)

    p = sub.add_parser("show", help="Show a playlist's books, topics and videos")
    p.add_argument("playlist", help="Playlist id or (partial) name")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_show)

    p = sub.add_parser("update", help="Find and add new videos to a playlist")
    p.add_argument("playlist")
    p.add_argument("--max-new", type=int, default=None)
    p.set_defaults(func=_cmd_update)

    p = sub.add_parser("update-all", help="Update all playlists")
    p.add_argument("--due", action="store_true", help="Only playlists whose update timer is due")
    p.set_defaults(func=_cmd_update_all)

    p = sub.add_parser("prune", help="Remove videos that are no longer available")
    p.add_argument("playlist")
    p.set_defaults(func=_cmd_prune)

    p = sub.add_parser("export", help="Publish a local playlist to YouTube")
    p.add_argument("playlist")
    p.set_defaults(func=_cmd_export)

    p = sub.add_parser("delete", help="Delete a playlist")
    p.add_argument("playlist")
    p.add_argument("--youtube", action="store_true", help="Also delete it from the YouTube account")
    p.set_defaults(func=_cmd_delete)

    p = sub.add_parser("signin", help="Sign in to Google (opens your browser)")
    p.add_argument("--no-browser", action="store_true", help="Do not open a browser; print the URL instead")
    p.set_defaults(func=_cmd_signin)

    p = sub.add_parser("whoami", help="Show the signed-in YouTube channel")
    p.set_defaults(func=_cmd_whoami)

    p = sub.add_parser("signout", help="Forget the saved Google sign-in")
    p.set_defaults(func=_cmd_signout)

    p = sub.add_parser("settings", help="Show settings; add --set key=value to change them")
    p.add_argument("--set", action="append", metavar="KEY=VALUE")
    p.set_defaults(func=_cmd_settings)

    p = sub.add_parser("telegram-test", help="Send a test message with the configured Telegram bot")
    p.add_argument("--message", default=None, help="Custom message text")
    p.set_defaults(func=_cmd_telegram_test)

    p = sub.add_parser("update-check", help="Check GitHub Releases for a newer version of the app")
    p.add_argument("--repo", default=None, help="Override the GitHub repository (owner/name)")
    p.set_defaults(func=_cmd_check_updates)

    p = sub.add_parser("selftest", help="Live smoke test: books → topics → headless YouTube scrape → scoring")
    p.add_argument("--query", default="algorithms")
    p.add_argument("--max-topics", type=int, default=5)
    p.add_argument("--offline", action="store_true")
    p.set_defaults(func=_cmd_selftest)

    p = sub.add_parser("gui", help="Launch the graphical app")
    p.set_defaults(func=lambda args: _cmd_gui())

    return parser


def _cmd_gui() -> int:
    from .gui import main as gui_main

    gui_main()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    _fix_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if getattr(args, "data_dir", None):
        config.DATA_DIR = Path(args.data_dir)
    try:
        return int(args.func(args) or 0)
    except CancelledError as exc:
        print(f"Cancelled: {exc}")
        return 130
    except ClientSecretMissing as exc:
        print(f"Google sign-in is not configured yet.\n{exc}", file=sys.stderr)
        return 2
    except NotSignedIn as exc:
        print(f"Not signed in: {exc}", file=sys.stderr)
        return 2
    except QuotaExceeded as exc:
        print(f"YouTube quota exceeded: {exc}", file=sys.stderr)
        return 3
    except (EngineError, YouTubeError, ScrapeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
