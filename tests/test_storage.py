import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from youtube_university import config
from youtube_university.models import Book, PlaylistRecord, Topic, Video, iso, utc_now
from youtube_university.storage import Storage


class TestStorage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage = Storage(self.tmp.name)

    def test_settings_defaults_and_roundtrip(self):
        settings = self.storage.load_settings()
        self.assertEqual(settings["max_topics"], config.DEFAULT_SETTINGS["max_topics"])
        # Fresh-install defaults for the playlist setup options.
        self.assertEqual(settings["videos_per_topic"], 10)
        self.assertEqual(settings["max_videos"], 100)
        self.assertEqual(settings["min_duration_seconds"], 180)
        self.assertEqual(settings["privacy"], "unlisted")
        updated = self.storage.update_settings({"max_videos": 40, "privacy": "unlisted"})
        self.assertEqual(updated["max_videos"], 40)
        self.assertEqual(updated["privacy"], "unlisted")
        self.assertEqual(self.storage.load_settings()["max_videos"], 40)
        on_disk = json.loads((Path(self.tmp.name) / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["privacy"], "unlisted")

    def test_corrupt_files_do_not_crash(self):
        (Path(self.tmp.name) / "settings.json").write_text("{not json", encoding="utf-8")
        (Path(self.tmp.name) / "playlists.json").write_text("[]garbage", encoding="utf-8")
        self.assertEqual(self.storage.load_settings()["max_topics"], config.DEFAULT_SETTINGS["max_topics"])
        self.assertEqual(self.storage.list_playlists(), [])
        self.assertTrue((Path(self.tmp.name) / "settings.json.corrupt").exists())

    def test_library_add_and_dedupe(self):
        a = Book(isbn13="9780470169827", isbn10="0470169828", title="Organic Chemistry",
                 authors=["T. W. Graham Solomons"], subjects=["Organic Chemistry"])
        added = self.storage.add_book(a)
        self.storage.add_book(Book(isbn13="9780470169827", title="Organic Chemistry", description="Longer description"))
        books = self.storage.list_books()
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0].description, "Longer description")
        # same generic title, different author -> distinct record
        self.storage.add_book(Book(title="Organic Chemistry", authors=["John E. McMurry"]))
        self.assertEqual(len(self.storage.list_books()), 2)
        self.assertIsNotNone(self.storage.get_book("9780470169827"))
        self.assertTrue(self.storage.remove_book("9780470169827"))
        self.assertEqual(len(self.storage.list_books()), 1)

    def test_playlist_crud(self):
        record = PlaylistRecord(
            name="Calculus Companion",
            books=[Book(title="Calculus", authors=["James Stewart"]).to_dict()],
            topics=[Topic(name="Calculus", queries=["Calculus lecture"]).to_dict()],
            videos=[Video(video_id="v1", title="Calculus Lecture 1", position=1).to_dict()],
        )
        self.storage.save_playlist(record)
        loaded = self.storage.get_playlist(record.id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.name, "Calculus Companion")
        self.assertEqual(loaded.active_count(), 1)
        self.assertTrue(loaded.is_local)
        loaded.name = "Calculus Companion v2"
        self.storage.save_playlist(loaded)
        self.assertEqual(len(self.storage.list_playlists()), 1)
        self.assertEqual(self.storage.get_playlist(record.id).name, "Calculus Companion v2")
        self.assertTrue(self.storage.delete_playlist(record.id))
        self.assertFalse(self.storage.delete_playlist(record.id))
        self.assertEqual(self.storage.list_playlists(), [])

    def test_playlist_due_logic(self):
        record = PlaylistRecord(name="X", auto_update=True, update_interval_hours=12)
        record.next_update_at = iso(utc_now() - timedelta(minutes=1))
        self.assertTrue(record.is_due())
        record.set_next_update()
        self.assertFalse(record.is_due())
        record.auto_update = False
        self.assertFalse(record.is_due())
        # channel counts skip unavailable videos
        record.videos = [
            Video(video_id="a", title="A", channel="Ch1", status="active").to_dict(),
            Video(video_id="b", title="B", channel="Ch1", status="unavailable").to_dict(),
        ]
        self.assertEqual(record.channel_counts(), {"Ch1": 1})
        self.assertEqual(record.next_position(), 1)


if __name__ == "__main__":
    unittest.main()
