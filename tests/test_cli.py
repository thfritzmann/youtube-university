"""CLI: bulk ISBN lists supplied with --book-file."""

from __future__ import annotations

import argparse
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from youtube_university import cli
from youtube_university.models import Book
from youtube_university.playlist_engine import EngineError


def make_book(isbn13: str, title: str) -> Book:
    return Book(isbn13=isbn13, title=title, authors=["Someone"])


class FakeFinder:
    def __init__(self, books):
        self.books = {b.isbn13: b for b in books}
        self.calls: list[str] = []

    def lookup_isbn(self, isbn):
        self.calls.append(isbn)
        return self.books.get(isbn)

    def search(self, query, limit=1):
        return []


class FakeEngine:
    def __init__(self, finder):
        self.finder = finder


class BookFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write_file(self, name: str, text: str) -> Path:
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_collect_book_refs_merges_book_args_and_files(self):
        path = self.write_file("isbns.txt", "9780470169827\n9780131103627, bad 9780470169828\n")
        args = argparse.Namespace(book=["9780495112587"], book_file=[str(path)])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            refs, from_files = cli._collect_book_refs(args)
        self.assertEqual(refs, ["9780495112587", "9780470169827", "9780131103627"])
        self.assertTrue(from_files)
        out = buf.getvalue()
        self.assertIn("Loaded 2 ISBN(s)", out)
        self.assertIn("Ignoring 1 invalid ISBN(s)", out)
        self.assertIn("9780470169828", out)

    def test_multiple_book_files(self):
        a = self.write_file("a.txt", "9780470169827")
        b = self.write_file("b.txt", "9780131103627")
        with contextlib.redirect_stdout(io.StringIO()):
            refs, from_files = cli._collect_book_refs(argparse.Namespace(book=None, book_file=[str(a), str(b)]))
        self.assertEqual(refs, ["9780470169827", "9780131103627"])
        self.assertTrue(from_files)

    def test_no_files_means_not_from_files(self):
        refs, from_files = cli._collect_book_refs(argparse.Namespace(book=["9780470169827"], book_file=None))
        self.assertEqual(refs, ["9780470169827"])
        self.assertFalse(from_files)

    def test_missing_book_file_raises_engine_error(self):
        with self.assertRaises(EngineError) as ctx:
            cli._collect_book_refs(argparse.Namespace(book=None, book_file=[str(self.dir / "nope.txt")]))
        self.assertIn("Could not read ISBN list", str(ctx.exception))

    def test_resolve_books_skips_unknown_isbns_from_files(self):
        book = make_book("9780470169827", "Organic Chemistry")
        engine = FakeEngine(FakeFinder([book]))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            books = cli._resolve_books(engine, ["9780470169827", "9780131103627"], skip_missing=True)
        self.assertEqual([b.isbn13 for b in books], ["9780470169827"])
        self.assertIn("Skipping ISBN 9780131103627", buf.getvalue())

    def test_resolve_books_still_fails_on_missing_isbn_without_skip(self):
        engine = FakeEngine(FakeFinder([]))
        with self.assertRaises(EngineError):
            cli._resolve_books(engine, ["9780470169827"])

    def test_create_without_books_reports_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["--data-dir", str(self.dir / "data"), "create", "My playlist"])
        self.assertEqual(code, 1)
        self.assertIn("--book-file", err.getvalue())

    def test_create_with_unreadable_book_file_reports_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main([
                "--data-dir", str(self.dir / "data"), "create", "My playlist",
                "--book-file", str(self.dir / "nope.txt"),
            ])
        self.assertEqual(code, 1)
        self.assertIn("Could not read ISBN list", err.getvalue())

    def test_book_file_option_parsed_for_create_and_topics(self):
        parser = cli.build_parser()
        args = parser.parse_args(["create", "P", "--book-file", "a.txt", "--book", "9780470169827"])
        self.assertEqual(args.book_file, ["a.txt"])
        self.assertEqual(args.book, ["9780470169827"])
        args = parser.parse_args(["topics", "--book-file", "a.txt", "--book-file", "b.txt"])
        self.assertEqual(args.book_file, ["a.txt", "b.txt"])


class RecordingEngine:
    """Engine stub that records the BuildOptions passed to create_playlist."""

    def __init__(self, finder):
        self.finder = finder
        self.settings = {}
        self.options = None
        self.name = None
        self.books = None
        self.closed = False

    def create_playlist(self, name, books, options=None, publish=True, description="", on_progress=None):
        self.name = name
        self.books = list(books)
        self.options = options
        return StubRecord()

    def close(self):
        self.closed = True


class StubRecord:
    name = "My playlist"
    id = "abc123"
    youtube_url = ""
    next_update_at = ""

    def active_count(self):
        return 0

    def topic_objects(self):
        return []


class CustomTopicsCliTests(unittest.TestCase):
    def test_topics_option_parsed_for_create_and_topics(self):
        parser = cli.build_parser()
        args = parser.parse_args(["create", "P", "--book", "9780470169827", "--topics", "A, B", "--topic", "C"])
        self.assertEqual(args.topics, "A, B")
        self.assertEqual(args.topic, ["C"])
        args = parser.parse_args(["topics", "--topics", "A; B", "--topic", "C"])
        self.assertEqual(args.topics, "A; B")
        self.assertEqual(args.topic, ["C"])

    def test_custom_topics_helper_merges_and_dedupes(self):
        args = argparse.Namespace(
            topics="Organic Chemistry, stereochemistry\n- Stereochemistry",
            topic=["Reaction Mechanisms", "Organic Chemistry"],
        )
        self.assertEqual(
            cli._custom_topics(args), ["Organic Chemistry", "stereochemistry", "Reaction Mechanisms"]
        )
        self.assertEqual(cli._custom_topics(argparse.Namespace()), [])

    def test_custom_topics_capped_with_note_on_stderr(self):
        from youtube_university.topics import MAX_CUSTOM_TOPICS

        names = ", ".join(f"Topic {i}" for i in range(MAX_CUSTOM_TOPICS + 3))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = cli._custom_topics(argparse.Namespace(topics=names))
        self.assertEqual(len(result), MAX_CUSTOM_TOPICS)
        self.assertIn(f"first {MAX_CUSTOM_TOPICS}", err.getvalue())

    def test_topics_command_previews_custom_topics_without_books(self):
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main([
                    "--data-dir", tmp, "topics",
                    "--topics", "Stereochemistry, Reaction Mechanisms", "--queries-per-topic", "1",
                ])
            self.assertEqual(code, 0)
            out = buf.getvalue()
        self.assertIn("Using your topics", out)
        self.assertIn("Stereochemistry  [user]", out)
        self.assertIn("search: Stereochemistry lecture", out)
        self.assertIn("Reaction Mechanisms  [user]", out)
        self.assertIn("search: Reaction Mechanisms lecture", out)

    def test_topics_command_requires_books_or_topics(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(["--data-dir", tmp, "topics"])
        self.assertEqual(code, 1)
        self.assertIn("--topics", err.getvalue())

    def test_create_passes_custom_topics_into_build_options(self):
        book = make_book("9780470169827", "Organic Chemistry")
        engine = RecordingEngine(FakeFinder([book]))
        buf = io.StringIO()
        with mock.patch.object(cli, "_make_engine", return_value=engine), contextlib.redirect_stdout(buf):
            code = cli.main([
                "--data-dir", ".", "create", "My playlist", "--book", "9780470169827",
                "--topics", "Stereochemistry, Reaction Mechanisms", "--topic", "NMR Spectroscopy", "--local",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(engine.name, "My playlist")
        self.assertEqual(
            engine.options.custom_topics, ["Stereochemistry", "Reaction Mechanisms", "NMR Spectroscopy"]
        )
        self.assertTrue(engine.closed)

    def test_create_with_topics_only_needs_no_books(self):
        # No --book / --book-file at all: --topics alone is enough.
        engine = RecordingEngine(FakeFinder([]))
        buf = io.StringIO()
        with mock.patch.object(cli, "_make_engine", return_value=engine), contextlib.redirect_stdout(buf):
            code = cli.main([
                "--data-dir", ".", "create", "Topic Only",
                "--topics", "Stereochemistry, Reaction Mechanisms", "--local",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(engine.name, "Topic Only")
        self.assertEqual(engine.books, [])
        self.assertEqual(engine.options.custom_topics, ["Stereochemistry", "Reaction Mechanisms"])
        self.assertTrue(engine.closed)

    def test_create_without_books_or_topics_mentions_topics_in_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["--data-dir", ".", "create", "Nothing"])
        self.assertEqual(code, 1)
        self.assertIn("--topics", err.getvalue())

    def test_create_without_topics_leaves_custom_topics_empty(self):
        book = make_book("9780470169827", "Organic Chemistry")
        engine = RecordingEngine(FakeFinder([book]))
        with mock.patch.object(cli, "_make_engine", return_value=engine), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["--data-dir", ".", "create", "My playlist", "--book", "9780470169827", "--local"])
        self.assertEqual(code, 0)
        self.assertEqual(engine.options.custom_topics, [])


if __name__ == "__main__":
    unittest.main()
