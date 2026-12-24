import threading
import unittest
from datetime import timedelta

from youtube_university.models import PlaylistRecord, iso, utc_now
from youtube_university.updater import AutoUpdater, describe_next_due, next_due_time


class StubEngine:
    """Minimal stand-in exposing what AutoUpdater touches."""

    def __init__(self, records, settings=None):
        self.settings = {"auto_update_enabled": True, "auto_update_on_launch": True}
        self.settings.update(settings or {})
        self.records = records
        self.op_lock = threading.RLock()
        self.calls = []

    @property
    def storage(self):
        return self

    def list_playlists(self):
        return self.records

    def update_all(self, only_due=True, on_progress=None):
        self.calls.append(only_due)
        return {"updated": [{"id": "p1", "name": "Due", "added": 2}], "skipped": [], "errors": []}


def make_records():
    now = utc_now()
    due = PlaylistRecord(name="Due", auto_update=True, next_update_at=iso(now - timedelta(hours=1)))
    later = PlaylistRecord(name="Later", auto_update=True, next_update_at=iso(now + timedelta(hours=5)))
    off = PlaylistRecord(name="Off", auto_update=False, next_update_at=iso(now - timedelta(hours=9)))
    return [due, later, off]


class UpdaterTests(unittest.TestCase):
    def test_next_due_time(self):
        records = make_records()
        due = next_due_time(records)
        self.assertIsNotNone(due)
        self.assertLessEqual(due, utc_now())
        self.assertIsNone(next_due_time([records[2]]))  # auto-update off

    def test_describe_next_due(self):
        now = utc_now()
        self.assertEqual(describe_next_due(None), "no scheduled updates")
        self.assertEqual(describe_next_due(now - timedelta(minutes=5), now), "due now")
        self.assertIn("next check in 1d", describe_next_due(now + timedelta(days=1, hours=2), now))
        self.assertIn("next check in 2h", describe_next_due(now + timedelta(hours=2, minutes=15), now))
        self.assertIn("next check in 12m", describe_next_due(now + timedelta(minutes=12), now))

    def test_tick_runs_due_updates(self):
        engine = StubEngine(make_records())
        events = []
        updater = AutoUpdater(engine, on_event=lambda level, msg: events.append((level, msg)))
        updater._tick()
        self.assertEqual(engine.calls, [True])
        self.assertTrue(any("Auto-update: added 2 new video(s)" in msg for _, msg in events))

    def test_tick_noop_when_disabled(self):
        engine = StubEngine(make_records(), settings={"auto_update_enabled": False})
        AutoUpdater(engine)._tick()
        self.assertEqual(engine.calls, [])

    def test_tick_noop_when_nothing_due(self):
        now = utc_now()
        records = [PlaylistRecord(name="Later", auto_update=True, next_update_at=iso(now + timedelta(hours=3)))]
        engine = StubEngine(records)
        AutoUpdater(engine)._tick()
        self.assertEqual(engine.calls, [])

    def test_tick_skips_when_engine_busy(self):
        engine = StubEngine(make_records())
        held, release = threading.Event(), threading.Event()

        def holder():  # another thread (the GUI worker) holds the operation lock
            with engine.op_lock:
                held.set()
                release.wait(3)

        thread = threading.Thread(target=holder)
        thread.start()
        self.assertTrue(held.wait(2))
        AutoUpdater(engine)._tick()
        self.assertEqual(engine.calls, [])
        release.set()
        thread.join(2)
        # once free again, the next tick proceeds
        AutoUpdater(engine)._tick()
        self.assertEqual(engine.calls, [True])

    def test_auto_update_on_launch_skips_first_tick(self):
        engine = StubEngine(make_records(), settings={"auto_update_on_launch": False})
        updater = AutoUpdater(engine)
        updater._tick()  # first tick skipped
        self.assertEqual(engine.calls, [])
        updater._tick()  # subsequent ticks run normally
        self.assertEqual(engine.calls, [True])


if __name__ == "__main__":
    unittest.main()
