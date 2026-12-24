"""CLI: bulk ISBN lists supplied with --book-file."""

from __future__ import annotations

import argparse
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
