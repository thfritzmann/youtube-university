"""Offline integration tests for PlaylistEngine using fake collaborators."""

import tempfile
import threading
import unittest
from unittest import mock

import requests

from youtube_university import config
from youtube_university.models import Book, Video, iso, utc_now
from youtube_university.playlist_engine import (
    BuildOptions,
    CancelledError,
    EngineError,
    PlaylistEngine,
    check_video_available,
)
from youtube_university.storage import Storage
from youtube_university.topics import MAX_CUSTOM_TOPICS, extract_topics
from youtube_university.youtube_api import NotSignedIn, QuotaExceeded
from youtube_university.youtube_scraper import ScrapeError


def settings():
    s = config.deep_copy_defaults()
    s.update({
        "max_topics": 5,
        "queries_per_topic": 2,
        "videos_per_topic": 2,
        "max_videos": 6,
        "min_duration_seconds": 180,
        "max_per_channel": 2,
        "max_new_per_update": 4,
        "update_interval_hours": 24,
        "results_per_query": 20,
        "min_score": 1.0,
    })
    return s


BOOK = Book(
    isbn13="9780470169827",
    isbn10="0470169828",
    title="Organic Chemistry",
    authors=["T. W. Graham Solomons"],
    published_year="1976",
    subjects=["Organic Chemistry", "Biochemistry"],
    description="Covers structure, reactions and mechanisms.",
    page_count=1268,
)


def vid(video_id, title, channel, views=50_000, duration=900, age_days=200.0, description="A university lecture."):
    return Video(
        video_id=video_id, title=title, channel=channel, duration=duration,
        view_count=views, age_days=age_days, description=description,
    )


def base_results():
    return {
        "Organic Chemistry lecture": [
            vid("oc1", "Organic Chemistry Lecture 1: Structure and Bonding", "ChemProf", 300_000),
            vid("oc2", "Organic Chemistry Lecture 2: Reactions", "ChemTutor", 150_000),
            vid("oc3", "Organic Chemistry Lecture 3: Mechanisms", "ChemProf", 90_000),
            vid("short1", "Organic Chemistry in 60 seconds", "Shorts", 1000, duration=60),
            vid("junk1", "Organic Chemistry prank", "Pranks", 900_000),
        ],
        "Organic Chemistry explained": [
            vid("oc2", "Organic Chemistry Lecture 2: Reactions", "ChemTutor", 150_000),
            vid("oc3", "Organic Chemistry Lecture 3: Mechanisms", "ChemProf", 90_000),
        ],
        "Biochemistry lecture": [
            vid("bio1", "Biochemistry Lecture 1: Amino Acids", "BioProf", 200_000),
            vid("bio2", "Biochemistry Lecture 2: Enzymes", "BioTutor", 100_000),
        ],
        "Biochemistry explained": [
            vid("bio3", "Biochemistry Explained: Metabolism", "BioProf", 70_000),
        ],
    }


class FakeFinder:
    def __init__(self):
        self.enriched = []

    def enrich(self, book):
        self.enriched.append(book.title)
        return Book.from_dict(book.to_dict())


class FakeScraper:
    def __init__(self, results=None, fail_queries=()):
        self.results = {k: list(v) for k, v in (results or base_results()).items()}
        self.queries = []
        self.fail_queries = set(fail_queries)
        self.closed = False

    def search(self, query, limit=20):
        self.queries.append(query)
        if query in self.fail_queries:
            raise ScrapeError(f"boom: {query}")
        return [Video.from_dict(v.to_dict()) for v in self.results.get(query, [])]

    def close(self):
        self.closed = True


class FakeYouTube:
    def __init__(self, signed_in=True):
        self.signed_in = signed_in
        self.playlists = {}
        self._counter = 0
        self.fail_add_after = None
        self.fail_all_adds = False

    def is_signed_in(self):
        return self.signed_in

    def create_playlist(self, title, description="", privacy="private"):
        if not self.signed_in:
            raise NotSignedIn("not signed in")
        self._counter += 1
        pid = f"YT{self._counter}"
        self.playlists[pid] = {"title": title, "description": description, "privacy": privacy, "items": []}
        return pid

    def add_videos(self, playlist_id, video_ids):
        if not self.signed_in:
            raise NotSignedIn("not signed in")
        added, failed = [], []
        entry = self.playlists[playlist_id]
        if self.fail_all_adds:
            return [], [
                {"video_id": vid, "error": "YouTube API error (409): Requested entity already exists"}
                for vid in video_ids
            ]
        for video_id in video_ids:
            if self.fail_add_after is not None and len(entry["items"]) >= self.fail_add_after:
                raise QuotaExceeded("quota exceeded")
            if video_id.startswith("missing"):
                failed.append({"video_id": video_id, "error": "404 videoNotFound"})
                continue
            item_id = f"IT{len(entry['items']) + 1}"
            entry["items"].append({"item_id": item_id, "video_id": video_id})
            added.append({"video_id": video_id, "item_id": item_id})
        return added, failed

    def list_playlist_items(self, playlist_id):
        entry = self.playlists[playlist_id]
        return [
            {"item_id": it["item_id"], "video_id": it["video_id"], "title": "", "position": i}
            for i, it in enumerate(entry["items"])
        ]

    def delete_playlist_item(self, item_id):
        for entry in self.playlists.values():
            entry["items"] = [it for it in entry["items"] if it["item_id"] != item_id]

    def delete_playlist(self, playlist_id):
        self.playlists.pop(playlist_id, None)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = settings()
        self.storage = Storage(self.tmp.name)
        self.storage.save_settings(self.settings)
        self.finder = FakeFinder()
        self.scraper = FakeScraper()
        self.youtube = FakeYouTube()
        self.engine = PlaylistEngine(
            storage=self.storage, youtube=self.youtube, scraper=self.scraper,
            finder=self.finder, settings=self.settings,
        )
        self.progress = []

    def progress_cb(self, stage, message, fraction):
        self.progress.append((stage, message, fraction))

    def make(self, publish=False, name="Organic Chemistry Companion", **option_overrides):
        option_overrides.setdefault("videos_per_topic", 3)
        options = BuildOptions.from_settings(self.settings, **option_overrides)
        return self.engine.create_playlist(
            name, [BOOK], options=options, publish=publish, on_progress=self.progress_cb
        )

    # -- create ----------------------------------------------------------
    def test_default_options(self):
        opts = BuildOptions()
        self.assertEqual((opts.videos_per_topic, opts.max_videos, opts.min_duration_seconds, opts.privacy),
                         (10, 100, 180, "unlisted"))
        from_defaults = BuildOptions.from_settings(config.deep_copy_defaults())
        self.assertEqual(
            (from_defaults.videos_per_topic, from_defaults.max_videos, from_defaults.min_duration_seconds, from_defaults.privacy),
            (10, 100, 180, "unlisted"),
        )
        self.assertEqual(BuildOptions.from_settings({}).privacy, "unlisted")

    def test_topics_from_book(self):
        names = [t.name for t in extract_topics([BOOK], max_topics=5, queries_per_topic=2)]
        self.assertEqual(names[:2], ["Organic Chemistry", "Biochemistry"])

    def test_create_local_playlist(self):
        record = self.make()
        self.assertTrue(record.is_local)
        self.assertEqual(len(self.youtube.playlists), 0)
        self.assertEqual(record.name, "Organic Chemistry Companion")
        self.assertEqual([t["name"] for t in record.topics][:2], ["Organic Chemistry", "Biochemistry"])
        # 6 videos, round-robin across the two topics
        self.assertEqual(record.active_count(), 6)
        self.assertEqual([v["topic"] for v in record.videos], ["Organic Chemistry", "Biochemistry"] * 3)
        ids = [v["video_id"] for v in record.videos]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids[:4], ["oc1", "bio1", "oc2", "bio2"])
        self.assertNotIn("short1", ids)  # too short
        self.assertNotIn("junk1", ids)  # below the quality bar
        self.assertEqual([v["position"] for v in record.videos], [1, 2, 3, 4, 5, 6])
        self.assertTrue(all(v["score"] >= 1.0 for v in record.videos))
        self.assertTrue(all(v["added_at"] for v in record.videos))
        # channel diversity: no channel appears more than twice
        channels = [v["channel"] for v in record.videos]
        self.assertTrue(all(channels.count(c) <= 2 for c in set(channels)))
        # metadata persisted
        self.assertEqual(record.books[0]["title"], "Organic Chemistry")
        self.assertIn("Organic Chemistry", record.description)
        self.assertIn("Topics covered", record.description)
        # next update in the future, due logic
        self.assertFalse(record.is_due())
        self.assertEqual(len(self.storage.list_playlists()), 1)
        self.assertEqual(self.finder.enriched, ["Organic Chemistry"])
        # progress is monotonic and ends at 1.0
        fractions = [f for _, _, f in self.progress]
        self.assertEqual(fractions, sorted(fractions))
        self.assertEqual(fractions[-1], 1.0)
        self.assertTrue(self.progress[-1][0] == "done")

    def test_create_publishes_to_youtube(self):
        record = self.make(publish=True)
        self.assertTrue(record.youtube_playlist_id)
        yt = self.youtube.playlists[record.youtube_playlist_id]
        self.assertEqual(yt["title"], "Organic Chemistry Companion")
        self.assertEqual(yt["privacy"], "unlisted")
        self.assertEqual([it["video_id"] for it in yt["items"]], [v["video_id"] for v in record.videos])
        self.assertEqual(record.videos[0]["playlist_item_id"], "IT1")
        self.assertEqual(record.youtube_url, f"https://www.youtube.com/playlist?list={record.youtube_playlist_id}")
        self.assertEqual(self.storage.get_playlist(record.id).youtube_playlist_id, record.youtube_playlist_id)

    def test_create_publish_requires_signin(self):
        self.youtube.signed_in = False
        with self.assertRaises(NotSignedIn):
            self.make(publish=True)
        self.assertEqual(self.storage.list_playlists(), [])

    def test_create_validation(self):
        options = BuildOptions.from_settings(self.settings)
        with self.assertRaises(EngineError):
            self.engine.create_playlist("   ", [BOOK], options=options, publish=False)
        with self.assertRaises(EngineError):
            self.engine.create_playlist("Name", [], options=options, publish=False)

    def test_creating_a_playlist_saves_its_textbooks_to_the_library(self):
        record = self.make()  # local playlist
        self.assertEqual([b.title for b in self.storage.list_books()], ["Organic Chemistry"])
        self.assertEqual(self.storage.list_books()[0].isbn13, BOOK.isbn13)
        # Creating another playlist does not duplicate the library entry.
        self.make(name="Another playlist")
        self.assertEqual(len(self.storage.list_books()), 1)
        self.assertEqual(record.books[0]["title"], "Organic Chemistry")

    def test_create_when_search_returns_nothing(self):
        self.scraper.results = {}
        with self.assertRaises(EngineError):
            self.make()
        self.assertEqual(self.storage.list_playlists(), [])

    def test_create_tolerates_single_failed_query(self):
        self.scraper = FakeScraper(fail_queries={"Organic Chemistry explained"})
        self.engine = PlaylistEngine(
            storage=self.storage, youtube=self.youtube, scraper=self.scraper, finder=self.finder, settings=self.settings
        )
        record = self.make()
        self.assertGreaterEqual(record.active_count(), 4)
        self.assertTrue(all(v["topic"] in ("Organic Chemistry", "Biochemistry") for v in record.videos))

    def test_cancellation(self):
        cancel = threading.Event()
        cancel.set()
        options = BuildOptions.from_settings(self.settings)
        with self.assertRaises(CancelledError):
            self.engine.create_playlist("X", [BOOK], options=options, publish=False, cancel=cancel)
        self.assertEqual(self.storage.list_playlists(), [])
        self.assertEqual(self.scraper.queries, [])

    def test_max_total_respected(self):
        record = self.make(max_videos=3)
        self.assertEqual(record.active_count(), 3)
        self.assertEqual([v["topic"] for v in record.videos], ["Organic Chemistry", "Biochemistry", "Organic Chemistry"])

    # -- user-supplied topics --------------------------------------------
    def custom_topic_results(self):
        """Search results for a playlist whose topics were supplied by the user."""
        return {
            "Stereochemistry lecture": [
                vid("st1", "Stereochemistry Lecture 1: Chirality", "ChemProf", 220_000),
                vid("st2", "Stereochemistry Lecture 2: Enantiomers", "ChemTutor", 120_000),
                vid("st3", "Stereochemistry Lecture 3: Diastereomers", "ChemProf", 80_000),
            ],
            "Stereochemistry explained": [
                vid("st2", "Stereochemistry Lecture 2: Enantiomers", "ChemTutor", 120_000),
            ],
            "Reaction Mechanisms lecture": [
                vid("rm1", "Reaction Mechanisms Lecture 1: Substitution", "MechProf", 180_000),
                vid("rm2", "Reaction Mechanisms Lecture 2: Elimination", "MechTutor", 90_000),
                vid("rm3", "Reaction Mechanisms Lecture 3: Addition", "MechProf", 60_000),
            ],
            "Reaction Mechanisms explained": [
                vid("rm4", "Reaction Mechanisms Explained: Rearrangement", "MechTutor", 70_000),
            ],
        }

    def test_custom_topics_replace_textbook_topics(self):
        self.scraper.results = self.custom_topic_results()
        record = self.make(custom_topics=["Stereochemistry", "Reaction Mechanisms"])
        # The playlist uses exactly the user's topics, marked as such.
        self.assertEqual([t["name"] for t in record.topics], ["Stereochemistry", "Reaction Mechanisms"])
        self.assertTrue(all(t["source"] == "user" for t in record.topics))
        self.assertEqual(record.topics[0]["queries"], ["Stereochemistry lecture", "Stereochemistry explained"])
        # Only queries for the user's topics were searched.
        self.assertEqual(
            set(self.scraper.queries),
            {
                "Stereochemistry lecture", "Stereochemistry explained",
                "Reaction Mechanisms lecture", "Reaction Mechanisms explained",
            },
        )
        self.assertEqual(record.active_count(), 6)
        self.assertEqual({v["topic"] for v in record.videos}, {"Stereochemistry", "Reaction Mechanisms"})
        # Settings and description keep the custom topics too.
        self.assertEqual(record.settings["custom_topics"], ["Stereochemistry", "Reaction Mechanisms"])
        self.assertIn("Topics covered: Stereochemistry, Reaction Mechanisms.", record.description)
        self.assertIn("Using your topics", [message for stage, message, _ in self.progress if stage == "topics"][0])

    def test_custom_topics_are_kept_when_the_playlist_updates(self):
        self.scraper.results = self.custom_topic_results()
        record = self.make(custom_topics=["Stereochemistry", "Reaction Mechanisms"])
        self.scraper.queries.clear()
        self.scraper.results["Stereochemistry lecture"].append(
            vid("st4", "Stereochemistry Lecture 4: Optical Activity", "NewChan", 40_000)
        )
        added = self.engine.update_playlist(record.id)
        by_id = {v.video_id: v for v in added}
        self.assertIn("st4", by_id)
        self.assertEqual(by_id["st4"].topic, "Stereochemistry")
        self.assertTrue(all(v.topic in ("Stereochemistry", "Reaction Mechanisms") for v in added))
        # The update searched the user's topics again, not topics derived from the book.
        self.assertEqual(
            set(self.scraper.queries),
            {
                "Stereochemistry lecture", "Stereochemistry explained",
                "Reaction Mechanisms lecture", "Reaction Mechanisms explained",
            },
        )
        stored = self.storage.get_playlist(record.id)
        self.assertEqual([t["name"] for t in stored.topics], ["Stereochemistry", "Reaction Mechanisms"])
        self.assertEqual(stored.settings["custom_topics"], ["Stereochemistry", "Reaction Mechanisms"])
        self.assertEqual(stored.active_count(), 6 + len(added))

    def test_create_playlist_from_topics_only(self):
        # No textbook: the playlist is built from the user's topics alone.
        self.scraper.results = self.custom_topic_results()
        options = BuildOptions.from_settings(
            self.settings, videos_per_topic=3, custom_topics=["Stereochemistry", "Reaction Mechanisms"]
        )
        record = self.engine.create_playlist(
            "Topic Only", [], options=options, publish=False, on_progress=self.progress_cb
        )
        self.assertEqual(record.books, [])
        self.assertEqual([t["name"] for t in record.topics], ["Stereochemistry", "Reaction Mechanisms"])
        self.assertEqual(record.active_count(), 6)
        self.assertEqual({v["topic"] for v in record.videos}, {"Stereochemistry", "Reaction Mechanisms"})
        # No textbook metadata lookups or 'books' progress stage happened.
        self.assertEqual(self.finder.enriched, [])
        self.assertNotIn("books", [stage for stage, _, _ in self.progress])
        self.assertTrue(
            record.description.startswith("Auto-curated by YouTube University from a custom list of topics.")
        )
        self.assertIn("Topics covered: Stereochemistry, Reaction Mechanisms.", record.description)
        self.assertNotIn("from:\n", record.description)
        self.assertEqual(record.settings["custom_topics"], ["Stereochemistry", "Reaction Mechanisms"])
        fractions = [f for _, _, f in self.progress]
        self.assertEqual(fractions, sorted(fractions))
        self.assertEqual(fractions[-1], 1.0)

    def test_topic_only_playlist_updates(self):
        self.scraper.results = self.custom_topic_results()
        options = BuildOptions.from_settings(
            self.settings, videos_per_topic=3, custom_topics=["Stereochemistry"]
        )
        record = self.engine.create_playlist("Topic Only", [], options=options, publish=False)
        self.assertEqual(record.active_count(), 3)
        self.scraper.queries.clear()
        self.scraper.results["Stereochemistry lecture"].append(
            vid("st4", "Stereochemistry Lecture 4: Optical Activity", "NewChan", 40_000)
        )
        added = self.engine.update_playlist(record.id)
        self.assertIn("st4", [v.video_id for v in added])
        self.assertTrue(all(v.topic == "Stereochemistry" for v in added))
        # The update keeps using the playlist's topics.
        self.assertTrue(self.scraper.queries)
        self.assertTrue(all(q.startswith("Stereochemistry") for q in self.scraper.queries))
        self.assertEqual(self.storage.get_playlist(record.id).books, [])

    def test_no_books_and_no_topics_is_rejected(self):
        options = BuildOptions.from_settings(self.settings)
        with self.assertRaises(EngineError) as ctx:
            self.engine.create_playlist("Name", [], options=options, publish=False)
        self.assertIn("textbook or enter at least one topic", str(ctx.exception))
        self.assertEqual(self.storage.list_playlists(), [])

    def test_blank_custom_topics_fall_back_to_textbook_topics(self):
        record = self.make(custom_topics=["   ", ",", ""])
        self.assertEqual([t["name"] for t in record.topics][:2], ["Organic Chemistry", "Biochemistry"])
        self.assertEqual(record.settings["custom_topics"], [])

    def test_build_options_parses_custom_topics(self):
        opts = BuildOptions.from_settings(
            self.settings, custom_topics="  1. Stereochemistry, reaction mechanisms\n\n- Stereochemistry\n"
        )
        self.assertEqual(opts.custom_topics, ["Stereochemistry", "reaction mechanisms"])
        self.assertEqual(opts.to_dict()["custom_topics"], ["Stereochemistry", "reaction mechanisms"])
        # Stored as a list in settings (e.g. in a saved playlist).
        self.assertEqual(BuildOptions.from_settings({"custom_topics": ["A", "B"]}).custom_topics, ["A", "B"])
        # Missing everywhere -> empty list, never a stringified default.
        self.assertEqual(BuildOptions.from_settings({}).custom_topics, [])
        self.assertEqual(BuildOptions.from_settings(None).custom_topics, [])

    def test_custom_topics_are_capped(self):
        names = [f"Topic {i}" for i in range(MAX_CUSTOM_TOPICS + 5)]
        opts = BuildOptions.from_settings(self.settings, custom_topics=names)
        self.assertEqual(len(opts.custom_topics), MAX_CUSTOM_TOPICS)
        self.assertEqual(opts.custom_topics[-1], f"Topic {MAX_CUSTOM_TOPICS - 1}")

    # -- updates ---------------------------------------------------------
    def test_check_and_update_local_playlist(self):
        record = self.make()
        self.scraper.results["Organic Chemistry lecture"].append(
            vid("oc5", "Organic Chemistry Lecture 4: Spectroscopy", "NewChan", 40_000)
        )
        self.scraper.results["Biochemistry lecture"].append(
            vid("bio4", "Biochemistry Lecture 3: DNA Replication", "NewChan2", 30_000)
        )

        preview = self.engine.check_for_updates(record.id, apply=False, on_progress=self.progress_cb)
        self.assertEqual({v.video_id for v in preview}, {"oc5", "bio4"})
        unchanged = self.storage.get_playlist(record.id)
        self.assertEqual(unchanged.active_count(), 6)
        self.assertEqual(unchanged.last_update_added, 0)

        added = self.engine.update_playlist(record.id, on_progress=self.progress_cb)
        self.assertEqual({v.video_id for v in added}, {"oc5", "bio4"})
        updated = self.storage.get_playlist(record.id)
        self.assertEqual(updated.active_count(), 8)
        self.assertEqual([v["video_id"] for v in updated.videos[-2:]], ["oc5", "bio4"])
        self.assertEqual([v["position"] for v in updated.videos[-2:]], [7, 8])
        self.assertEqual(updated.last_update_added, 2)
        self.assertFalse(updated.is_due())

        again = self.engine.update_playlist(record.id)
        self.assertEqual(again, [])
        self.assertEqual(self.storage.get_playlist(record.id).active_count(), 8)
        self.assertEqual(self.storage.get_playlist(record.id).last_update_added, 0)

    def test_update_youtube_playlist(self):
        record = self.make(publish=True)
        yt_id = record.youtube_playlist_id
        self.scraper.results["Organic Chemistry lecture"].append(
            vid("oc5", "Organic Chemistry Lecture 4: Spectroscopy", "NewChan", 40_000)
        )
        added = self.engine.update_playlist(record.id)
        self.assertEqual([v.video_id for v in added], ["oc5"])
        yt = self.youtube.playlists[yt_id]
        self.assertEqual(len(yt["items"]), 7)
        self.assertEqual(yt["items"][-1]["video_id"], "oc5")
        stored = self.storage.get_playlist(record.id)
        self.assertEqual(stored.videos[-1]["video_id"], "oc5")
        self.assertEqual(stored.videos[-1]["playlist_item_id"], yt["items"][-1]["item_id"])

    def test_update_does_not_readd_videos_already_on_youtube(self):
        record = self.make(publish=True)
        yt_id = record.youtube_playlist_id
        # simulate drift: a video exists on YouTube but is missing from the local record
        self.youtube.playlists[yt_id]["items"].append({"item_id": "IT99", "video_id": "oc7"})
        self.scraper.results["Organic Chemistry lecture"].append(
            vid("oc7", "Organic Chemistry Lecture 6: Kinetics", "DriftChan", 25_000)
        )
        added = self.engine.update_playlist(record.id)
        self.assertNotIn("oc7", [v.video_id for v in added])
        self.assertEqual([it["video_id"] for it in self.youtube.playlists[yt_id]["items"]].count("oc7"), 1)

    def test_update_youtube_requires_signin(self):
        record = self.make(publish=True)
        self.youtube.signed_in = False
        with self.assertRaises(NotSignedIn):
            self.engine.update_playlist(record.id)

    def test_update_respects_max_new(self):
        record = self.make()
        self.scraper.results["Organic Chemistry lecture"] += [
            vid("oc5", "Organic Chemistry Lecture 4: Spectroscopy", "NewChan", 40_000),
            vid("oc6", "Organic Chemistry Lecture 5: NMR", "NewChan2", 35_000),
        ]
        added = self.engine.update_playlist(record.id, max_new=1)
        self.assertEqual(len(added), 1)
        self.assertEqual(self.storage.get_playlist(record.id).active_count(), 7)

    def test_update_all_only_due(self):
        due = self.make(name="Due playlist")
        later = self.make(name="Later playlist")
        due_rec = self.storage.get_playlist(due.id)
        due_rec.next_update_at = "2000-01-01T00:00:00Z"
        self.storage.save_playlist(due_rec)
        later_rec = self.storage.get_playlist(later.id)
        later_rec.next_update_at = iso(utc_now().replace(year=utc_now().year + 1))
        self.storage.save_playlist(later_rec)

        report = self.engine.update_all(only_due=True)
        self.assertEqual([item["name"] for item in report["updated"]], ["Due playlist"])
        self.assertEqual([item["name"] for item in report["skipped"]], ["Later playlist"])
        self.assertEqual(report["errors"], [])
        self.assertFalse(self.storage.get_playlist(due.id).is_due())

    def test_update_all_continues_after_error(self):
        bad = self.make(name="Bad playlist")
        rec = self.storage.get_playlist(bad.id)
        rec.next_update_at = "2000-01-01T00:00:00Z"
        self.storage.save_playlist(rec)
        self.scraper.fail_queries = {
            "Organic Chemistry lecture", "Organic Chemistry explained",
            "Biochemistry lecture", "Biochemistry explained",
        }
        report = self.engine.update_all(only_due=True)
        self.assertEqual(report["updated"], [])
        self.assertEqual(len(report["errors"]), 1)
        self.assertEqual(report["errors"][0]["name"], "Bad playlist")
        self.assertFalse(self.storage.get_playlist(bad.id).is_due())

    # -- export / prune / delete --------------------------------------------
    def test_export_local_playlist(self):
        record = self.make()
        exported = self.engine.export_local_playlist(record.id)
        self.assertTrue(exported.youtube_playlist_id)
        self.assertEqual(len(self.youtube.playlists[exported.youtube_playlist_id]["items"]), 6)
        for entry in exported.videos:
            self.assertTrue(entry["playlist_item_id"])
        with self.assertRaises(EngineError):
            self.engine.export_local_playlist(record.id)  # already exported

    def test_export_requires_signin(self):
        record = self.make()
        self.youtube.signed_in = False
        with self.assertRaises(NotSignedIn):
            self.engine.export_local_playlist(record.id)

    def test_prune_local_playlist(self):
        record = self.make()
        with mock.patch(
            "youtube_university.playlist_engine.check_video_available",
            side_effect=lambda vid, **_: vid != "oc2",
        ):
            removed = self.engine.prune_unavailable(record.id)
        self.assertEqual(removed, 1)
        stored = self.storage.get_playlist(record.id)
        self.assertEqual(stored.active_count(), 5)
        statuses = {v["video_id"]: v["status"] for v in stored.videos}
        self.assertEqual(statuses["oc2"], "unavailable")
        self.assertEqual(statuses["oc1"], "active")

    def test_prune_youtube_playlist_removes_item(self):
        record = self.make(publish=True)
        yt_id = record.youtube_playlist_id
        with mock.patch(
            "youtube_university.playlist_engine.check_video_available",
            side_effect=lambda vid, **_: vid != "oc2",
        ):
            removed = self.engine.prune_unavailable(record.id)
        self.assertEqual(removed, 1)
        remaining = [it["video_id"] for it in self.youtube.playlists[yt_id]["items"]]
        self.assertNotIn("oc2", remaining)
        self.assertEqual(len(remaining), 5)
        stored = self.storage.get_playlist(record.id)
        pruned = next(v for v in stored.videos if v["video_id"] == "oc2")
        self.assertEqual(pruned["status"], "unavailable")
        self.assertEqual(pruned["playlist_item_id"], "")

    def test_toggle_auto_update(self):
        record = self.make()
        updated = self.engine.set_auto_update(record.id, False)
        self.assertFalse(updated.auto_update)
        self.assertFalse(self.storage.get_playlist(record.id).is_due())
        updated = self.engine.set_auto_update(record.id, True)
        self.assertTrue(updated.auto_update)

    def test_delete_playlist(self):
        record = self.make(publish=True)
        yt_id = record.youtube_playlist_id
        self.engine.delete_playlist(record.id, delete_from_youtube=True)
        self.assertNotIn(yt_id, self.youtube.playlists)
        self.assertIsNone(self.storage.get_playlist(record.id))

    def test_partial_publish_quota_failure_keeps_record(self):
        self.youtube.fail_add_after = 2
        options = BuildOptions.from_settings(self.settings, videos_per_topic=3)
        with self.assertRaises(EngineError) as ctx:
            self.engine.create_playlist("Partial", [BOOK], options=options, publish=True)
        self.assertIn("only 2 of 6", str(ctx.exception))
        records = self.storage.list_playlists()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].active_count(), 2)
        self.assertTrue(records[0].youtube_playlist_id)

    def test_publish_where_no_video_could_be_added_reports_error_and_keeps_record(self):
        self.youtube.fail_all_adds = True
        options = BuildOptions.from_settings(self.settings, videos_per_topic=2)
        with self.assertRaises(EngineError) as ctx:
            self.engine.create_playlist("All failed", [BOOK], options=options, publish=True)
        self.assertIn("only 0 of", str(ctx.exception))
        self.assertIn("409", str(ctx.exception))
        records = self.storage.list_playlists()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].active_count(), 0)
        self.assertTrue(records[0].youtube_playlist_id)

    def test_video_missing_on_add_is_skipped(self):
        self.scraper.results["Organic Chemistry lecture"][0].video_id = "missing-oc1"
        record = self.make(publish=True)
        ids = [v["video_id"] for v in record.videos]
        self.assertNotIn("missing-oc1", ids)
        # the dead video is dropped; the other five selected videos remain
        self.assertEqual(record.active_count(), 5)

    # -- Telegram notifications ------------------------------------------
    def enable_telegram(self):
        self.engine.settings["telegram_bot_token"] = "123456789:TEST-token-not-real"
        self.engine.settings["telegram_chat_id"] = "9250414461"
        self.engine.settings["telegram_notifications"] = True

    def test_creating_a_playlist_sends_a_telegram_message(self):
        self.enable_telegram()
        with mock.patch("youtube_university.telegram.send_message", return_value={"ok": True}) as send:
            record = self.make(name="Organic Chemistry Companion", publish=True)
        self.assertEqual(send.call_count, 1)
        args = send.call_args[0]
        self.assertEqual(args[0], "123456789:TEST-token-not-real")
        self.assertEqual(args[1], "9250414461")
        self.assertIn("new playlist “Organic Chemistry Companion” with 6 videos", args[2])
        self.assertIn(record.youtube_playlist_id, args[2])

    def test_updates_notify_only_when_videos_are_actually_added(self):
        record = self.make()  # created while Telegram is off
        self.enable_telegram()
        with mock.patch("youtube_university.telegram.send_message", return_value={"ok": True}) as send:
            self.assertEqual(self.engine.update_playlist(record.id), [])
            self.assertEqual(send.call_count, 0)  # nothing new -> no message
            self.scraper.results["Organic Chemistry lecture"].append(
                vid("oc5", "Organic Chemistry Lecture 4: Spectroscopy", "NewChan", 40_000)
            )
            added = self.engine.update_playlist(record.id)
        self.assertEqual([v.video_id for v in added], ["oc5"])
        self.assertEqual(send.call_count, 1)
        text = send.call_args[0][2]
        self.assertIn("1 new video added to “Organic Chemistry Companion”", text)
        self.assertIn("Organic Chemistry Lecture 4: Spectroscopy — NewChan", text)
        self.assertIn("https://youtu.be/oc5", text)

    def test_previewing_an_update_does_not_notify(self):
        record = self.make()
        self.enable_telegram()
        self.scraper.results["Organic Chemistry lecture"].append(
            vid("oc5", "Organic Chemistry Lecture 4: Spectroscopy", "NewChan", 40_000)
        )
        with mock.patch("youtube_university.telegram.send_message") as send:
            preview = self.engine.check_for_updates(record.id, apply=False)
        self.assertEqual([v.video_id for v in preview], ["oc5"])
        send.assert_not_called()

    def test_telegram_failure_does_not_break_playlist_updates(self):
        from youtube_university.telegram import TelegramError

        record = self.make()
        self.enable_telegram()
        self.scraper.results["Organic Chemistry lecture"].append(
            vid("oc5", "Organic Chemistry Lecture 4: Spectroscopy", "NewChan", 40_000)
        )
        with mock.patch("youtube_university.telegram.send_message", side_effect=TelegramError("Telegram is down")):
            added = self.engine.update_playlist(record.id)
        self.assertEqual([v.video_id for v in added], ["oc5"])
        self.assertEqual(self.storage.get_playlist(record.id).active_count(), 7)

    def test_no_telegram_message_when_not_configured_or_disabled(self):
        with mock.patch("youtube_university.telegram.send_message") as send:
            self.make()  # default settings: no token
            self.enable_telegram()
            self.engine.settings["telegram_notifications"] = False
            self.make(name="Quiet playlist")
        send.assert_not_called()

    def test_check_video_available_handles_errors(self):
        class Resp:
            def __init__(self, code):
                self.status_code = code

        with mock.patch("youtube_university.playlist_engine.requests.get", return_value=Resp(200)):
            self.assertTrue(check_video_available("abc"))
        with mock.patch("youtube_university.playlist_engine.requests.get", return_value=Resp(404)):
            self.assertFalse(check_video_available("abc"))
        with mock.patch("youtube_university.playlist_engine.requests.get", side_effect=requests.ConnectionError("down")):
            self.assertIsNone(check_video_available("abc"))


if __name__ == "__main__":
    unittest.main()
