"""JSON-file persistence for settings, the book library and playlist records."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Optional

from . import config
from .models import Book, PlaylistRecord


class StorageError(RuntimeError):
    pass


class Storage:
    """Thread-safe JSON store rooted at ``data_dir`` (defaults to project data/)."""

    def __init__(self, data_dir: Path | str | None = None):
        self.data_dir = Path(data_dir) if data_dir else config.DATA_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings_file = self.data_dir / "settings.json"
        self.library_file = self.data_dir / "library.json"
        self.playlists_file = self.data_dir / "playlists.json"
        self._lock = threading.RLock()

    # -- low level ---------------------------------------------------------
    def _read(self, path: Path, default: Any) -> Any:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            # Corrupt JSON: keep a copy for the user and start fresh rather
            # than wedging the app on every launch.
            try:
                backup = path.with_suffix(path.suffix + ".corrupt")
                os.replace(path, backup)
            except OSError:
                pass
            return default

    def _write(self, path: Path, payload: Any) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except OSError as exc:  # pragma: no cover - disk problems
            raise StorageError(f"Could not write {path}: {exc}") from exc

    # -- settings ----------------------------------------------------------
    def load_settings(self) -> dict[str, Any]:
        with self._lock:
            raw = self._read(self.settings_file, {})
            return config.merge_settings(raw if isinstance(raw, dict) else {})

    def save_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            merged = config.merge_settings(settings)
            self._write(self.settings_file, merged)
            return merged

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.load_settings()
            current.update(patch)
            return self.save_settings(current)

    # -- library -----------------------------------------------------------
    def list_books(self) -> list[Book]:
        with self._lock:
            raw = self._read(self.library_file, [])
            if isinstance(raw, dict):
                raw = raw.get("books", [])
            return [Book.from_dict(item) for item in raw if isinstance(item, dict)]

    def _save_books(self, books: list[Book]) -> None:
        self._write(self.library_file, [b.to_dict() for b in books])

    def add_book(self, book: Book) -> Book:
        """Insert or refresh a book in the library (matched by ISBN or title)."""
        with self._lock:
            books = self.list_books()
            for existing in books:
                if _same_book(existing, book):
                    if len(book.subjects) > len(existing.subjects):
                        existing.subjects = list(book.subjects)
                    if len(book.description) > len(existing.description):
                        existing.description = book.description
                    existing.merge_missing(book)
                    self._save_books(books)
                    return existing
            books.append(book)
            self._save_books(books)
            return book

    def get_book(self, key: str) -> Optional[Book]:
        key_norm = str(key or "").strip().lower()
        for book in self.list_books():
            if key_norm and key_norm in {
                book.isbn13.lower(), book.isbn10.lower(), book.title.lower(), book.key.lower()
            }:
                return book
        return None

    def remove_book(self, key: str) -> bool:
        with self._lock:
            books = self.list_books()
            key_norm = str(key or "").strip().lower()
            remaining = [
                b for b in books
                if key_norm not in {b.isbn13.lower(), b.isbn10.lower(), b.title.lower(), b.key.lower()}
            ]
            if len(remaining) == len(books):
                return False
            self._save_books(remaining)
            return True

    # -- playlists ---------------------------------------------------------
    def list_playlists(self) -> list[PlaylistRecord]:
        with self._lock:
            raw = self._read(self.playlists_file, [])
            if isinstance(raw, dict):
                raw = raw.get("playlists", [])
            records = [PlaylistRecord.from_dict(item) for item in raw if isinstance(item, dict)]
            records.sort(key=lambda r: r.created_at)
            return records

    def _save_playlists(self, records: list[PlaylistRecord]) -> None:
        self._write(self.playlists_file, [r.to_dict() for r in records])

    def get_playlist(self, playlist_id: str) -> Optional[PlaylistRecord]:
        for record in self.list_playlists():
            if record.id == playlist_id:
                return record
        return None

    def save_playlist(self, record: PlaylistRecord) -> PlaylistRecord:
        with self._lock:
            records = self.list_playlists()
            for idx, existing in enumerate(records):
                if existing.id == record.id:
                    records[idx] = record
                    break
            else:
                records.append(record)
            self._save_playlists(records)
            return record

    def delete_playlist(self, playlist_id: str) -> bool:
        with self._lock:
            records = self.list_playlists()
            remaining = [r for r in records if r.id != playlist_id]
            if len(remaining) == len(records):
                return False
            self._save_playlists(remaining)
            return True


def _same_book(a: Book, b: Book) -> bool:
    if a.isbn13 and a.isbn13 == b.isbn13:
        return True
    if a.isbn10 and a.isbn10 == b.isbn10:
        return True
    if not (a.title and b.title and a.title.strip().lower() == b.title.strip().lower()):
        return False
    # Same generic title ("Organic Chemistry") is only the same book when the
    # first author agrees too - or when one record has no author at all.
    if not a.authors or not b.authors:
        return True
    return a.authors[0].strip().lower() == b.authors[0].strip().lower()
