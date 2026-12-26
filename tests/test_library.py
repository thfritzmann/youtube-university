"""Library helpers: alphabetical ordering, filtering and the cover-image cache."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from youtube_university import library
from youtube_university.models import Book


def make_cover_bytes(size=(300, 450), fmt="JPEG", color=(180, 60, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


class FakeResponse:
    def __init__(self, body: bytes = b"", status_code: int = 200):
        self.body = body
        self.status_code = status_code
        self.closed = False

    def iter_content(self, chunk_size: int = 65536):
        for i in range(0, len(self.body), chunk_size):
            yield self.body[i:i + chunk_size]

    def close(self) -> None:
        self.closed = True


class TestSorting(unittest.TestCase):
    def test_alphabetical_ignoring_case_and_articles(self):
        books = [
            Book(isbn13="9780000000001", title="The Zebra Book", authors=["Zed"]),
            Book(isbn13="9780000000002", title="organic chemistry", authors=["Solomons"]),
            Book(isbn13="9780000000003", title="A Brief History of Time", authors=["Hawking"]),
            Book(isbn13="9780000000004", title="An Introduction to Algorithms", authors=["CLRS"]),
            Book(isbn13="9780000000005", title="Organic Chemistry", authors=["McMurry"]),
        ]
        ordered = [b.title for b in library.sort_books(books)]
        # "A Brief …" < "An Introduction …" (articles ignored), then the two
        # "Organic Chemistry" books by author ("McMurry" < "Solomons"), then Z.
        self.assertEqual(ordered, [
            "A Brief History of Time",
            "An Introduction to Algorithms",
            "Organic Chemistry",
            "organic chemistry",
            "The Zebra Book",
        ])

    def test_same_title_sorted_by_author(self):
        a = Book(isbn13="9780000000002", title="Organic Chemistry", authors=["Solomons"])
        b = Book(isbn13="9780000000001", title="Organic Chemistry", authors=["McMurry"])
        self.assertEqual([x.isbn13 for x in library.sort_books([a, b])], ["9780000000001", "9780000000002"])

    def test_sort_key_uses_title_only_articles(self):
        # "Theory" must not lose its leading "The" because it is part of the word.
        self.assertEqual(library.sort_key(Book(title="Theory of Everything")), ("theory of everything", "", ""))
        self.assertEqual(library.sort_key(Book(title="The Theory of Everything")), ("theory of everything", "", ""))


class TestFilter(unittest.TestCase):
    def setUp(self):
        self.book = Book(
            isbn13="9780470169827", isbn10="0470169828", title="Organic Chemistry",
            authors=["T. W. Graham Solomons"], publisher="Wiley",
        )

    def test_matches_title_author_isbn_publisher(self):
        self.assertTrue(library.matches_filter(self.book, ""))
        self.assertTrue(library.matches_filter(self.book, "   "))
        self.assertTrue(library.matches_filter(self.book, "organic"))
        self.assertTrue(library.matches_filter(self.book, "SOLOMONS"))
        self.assertTrue(library.matches_filter(self.book, "9780470169827"))
        self.assertTrue(library.matches_filter(self.book, "0470169828"))
        self.assertTrue(library.matches_filter(self.book, "organic wiley"))

    def test_all_words_must_match(self):
        self.assertFalse(library.matches_filter(self.book, "organic physics"))
        self.assertFalse(library.matches_filter(self.book, "calculus"))


class TestCoverUrls(unittest.TestCase):
    def test_candidates_prefer_stored_url_then_openlibrary_isbn(self):
        book = Book(
            isbn13="9780470169827", isbn10="0470169828",
            cover_url="http://books.google.com/books/content?id=X&printsec=frontcover",
        )
        urls = library.candidate_cover_urls(book)
        self.assertEqual(urls[0], "https://books.google.com/books/content?id=X&printsec=frontcover")
        self.assertIn("https://covers.openlibrary.org/b/isbn/9780470169827-M.jpg", urls)
        self.assertIn("https://covers.openlibrary.org/b/isbn/0470169828-M.jpg", urls)
        self.assertEqual(len(urls), len(set(urls)))

    def test_dedupes_and_ignores_non_http(self):
        ol = "https://covers.openlibrary.org/b/isbn/9780470169827-M.jpg"
        book = Book(isbn13="9780470169827", cover_url=ol)
        self.assertEqual(library.candidate_cover_urls(book), [ol])
        self.assertEqual(library.candidate_cover_urls(Book(title="No ISBN", cover_url="javascript:alert(1)")), [])

    def test_cache_path_uses_isbn_or_title_hash(self):
        self.assertEqual(library.cover_cache_path("data", Book(isbn13="9780470169827")).name, "isbn13-9780470169827.png")
        self.assertEqual(library.cover_cache_path("data", Book(isbn10="0470169828")).name, "isbn10-0470169828.png")
        title_only = library.cover_cache_path("data", Book(title="A Book"))
        self.assertTrue(title_only.name.startswith("key-"))
        self.assertEqual(title_only.suffix, ".png")
        self.assertEqual(title_only, library.cover_cache_path("data", Book(title="A Book")))


class TestThumbnails(unittest.TestCase):
    def test_thumbnail_is_a_bounded_png(self):
        png = library.image_to_png_thumbnail(make_cover_bytes((600, 900)))
        self.assertIsNotNone(png)
        with Image.open(io.BytesIO(png)) as img:
            self.assertEqual(img.format, "PNG")
            self.assertEqual((img.width, img.height), library.THUMB_SIZE)

    def test_landscape_cover_keeps_aspect_ratio(self):
        png = library.image_to_png_thumbnail(make_cover_bytes((800, 400)))
        self.assertIsNotNone(png)
        with Image.open(io.BytesIO(png)) as img:
            self.assertLessEqual(img.width, library.THUMB_SIZE[0])
            self.assertLessEqual(img.height, library.THUMB_SIZE[1])
            self.assertAlmostEqual(img.width / img.height, 2.0, places=1)

    def test_rejects_tiny_placeholder_and_garbage(self):
        self.assertIsNone(library.image_to_png_thumbnail(make_cover_bytes((1, 1), fmt="GIF")))
        self.assertIsNone(library.image_to_png_thumbnail(b"not an image"))
        self.assertIsNone(library.image_to_png_thumbnail(b""))


class TestCoverCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.book = Book(
            isbn13="9780470169827", title="Organic Chemistry",
            cover_url="https://example.test/cover.jpg",
        )

    def test_downloads_once_then_serves_from_cache(self):
        cover = make_cover_bytes((300, 450))
        with mock.patch.object(library, "_download", return_value=cover) as download:
            path = library.ensure_cover(self.book, self.dir)
            self.assertIsNotNone(path)
            self.assertTrue(path.is_file())
            self.assertEqual(path, library.cover_cache_path(self.dir, self.book))
            self.assertEqual(download.call_count, 1)
            # Second call is served from the cache - no network request.
            self.assertEqual(library.ensure_cover(self.book, self.dir), path)
            self.assertEqual(download.call_count, 1)
        self.assertEqual(library.cached_cover(self.dir, self.book), path)

    def test_falls_back_to_the_next_url(self):
        cover = make_cover_bytes((300, 450))
        calls: list[str] = []

        def fake_download(url, timeout=12.0, session=None):
            calls.append(url)
            return None if len(calls) == 1 else cover

        with mock.patch.object(library, "_download", side_effect=fake_download):
            path = library.ensure_cover(self.book, self.dir)
        self.assertIsNotNone(path)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], "https://example.test/cover.jpg")
        self.assertEqual(calls[1], "https://covers.openlibrary.org/b/isbn/9780470169827-M.jpg")

    def test_missing_cover_is_remembered(self):
        with mock.patch.object(library, "_download", return_value=None) as download:
            self.assertIsNone(library.ensure_cover(self.book, self.dir))
            first_calls = download.call_count
            self.assertGreaterEqual(first_calls, 1)
            self.assertIsNone(library.ensure_cover(self.book, self.dir))
            self.assertEqual(download.call_count, first_calls)  # negative result cached
        self.assertFalse(library.cover_cache_path(self.dir, self.book).exists())

    def test_blank_placeholder_is_treated_as_missing(self):
        tiny = make_cover_bytes((1, 1), fmt="GIF")
        with mock.patch.object(library, "_download", return_value=tiny):
            self.assertIsNone(library.ensure_cover(self.book, self.dir))
        self.assertFalse(library.cover_cache_path(self.dir, self.book).exists())

    def test_download_checks_status_and_size_limit(self):
        class Session:
            def __init__(self, resp):
                self.resp = resp

            def get(self, url, **kwargs):
                return self.resp

        good = FakeResponse(b"abc" * 100)
        self.assertEqual(library._download("https://example.test/a.jpg", session=Session(good)), b"abc" * 100)
        self.assertTrue(good.closed)
        not_found = FakeResponse(b"", status_code=404)
        self.assertIsNone(library._download("https://example.test/a.jpg", session=Session(not_found)))
        self.assertTrue(not_found.closed)
        with mock.patch.object(library, "MAX_COVER_BYTES", 100):
            too_big = FakeResponse(b"x" * 300)
            self.assertIsNone(library._download("https://example.test/a.jpg", session=Session(too_big)))
            self.assertTrue(too_big.closed)


class TestBackfill(unittest.TestCase):
    def test_books_from_existing_playlists_are_imported_once(self):
        from youtube_university.models import PlaylistRecord
        from youtube_university.storage import Storage

        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(tmp)
            book = Book(isbn13="9780470169827", title="Organic Chemistry", authors=["Solomons"])
            storage.save_playlist(PlaylistRecord(name="Old playlist", books=[book.to_dict()]))
            self.assertEqual(library.backfill_from_playlists(storage), 1)
            self.assertEqual([b.isbn13 for b in storage.list_books()], ["9780470169827"])
            # The marker stops a second import.
            self.assertEqual(library.backfill_from_playlists(storage), 0)
            # A book the user removes from the library never comes back.
            self.assertTrue(storage.remove_book("9780470169827"))
            self.assertEqual(library.backfill_from_playlists(storage), 0)
            self.assertEqual(storage.list_books(), [])


if __name__ == "__main__":
    unittest.main()
