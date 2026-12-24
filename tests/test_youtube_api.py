"""YouTube API client: adding videos to playlists.

Covers the intermittent ``409 ALREADY_EXISTS`` ("Requested entity already
exists") that YouTube returns for playlist inserts right after
``playlists.insert``: the video is looked up in the playlist and the insert is
either counted as added (it really is there) or retried with backoff.

No network or Google credentials are used: a scripted fake API stands in for
the YouTube service.
"""

from __future__ import annotations

import json
import tempfile
import unittest

from youtube_university.youtube_api import (
    NotSignedIn,
    QuotaExceeded,
    YouTubeClient,
    YouTubeError,
)


def conflict(reason: str = "alreadyExists") -> YouTubeError:
    """The error YouTube returns on a playlist insert conflict."""
    return YouTubeError(
        'YouTube API error (409): {"error": {"code": 409, "message": '
        f'"Requested entity already exists", "errors": [{{"reason": "{reason}"}}], '
        '"status": "ALREADY_EXISTS"}}',
        status=409,
        reason=reason,
    )


class FakeRequest:
    def __init__(self, kind: str, body=None, video_id: str = ""):
        self.kind = kind
        self.body = body
        self.video_id = video_id


class FakePlaylistItems:
    def __init__(self, api: "FakeApi"):
        self.api = api

    def insert(self, part=None, body=None):
        return FakeRequest("insert", body=body)

    def list(self, **kwargs):
        return FakeRequest("list", video_id=kwargs.get("videoId", ""))


class FakeService:
    def __init__(self, api: "FakeApi"):
        self.api = api

    def playlistItems(self):
        return FakePlaylistItems(self.api)


class FakeApi:
    """Scripted YouTube API.

    ``script(video_id, outcome, ...)`` queues responses for insert attempts of
    that video: a dict is returned (success), an exception instance is raised.
    The final outcome repeats for any further attempts. ``present`` holds the
    video ids the playlist actually contains (used by playlistItems.list).
    """

    def __init__(self):
        self.service = FakeService(self)
        self.outcomes: dict[str, list[object]] = {}
        self.present: set[str] = set()
        self.insert_calls: list[str] = []
        self.list_calls: list[str] = []

    def script(self, video_id: str, *outcomes: object) -> None:
        self.outcomes[video_id] = list(outcomes)

    def execute(self, request: FakeRequest) -> dict:
        if request.kind == "insert":
            video_id = request.body["snippet"]["resourceId"]["videoId"]
            self.insert_calls.append(video_id)
            queue = self.outcomes.get(video_id) or [{"id": f"ITEM-{video_id}"}]
            outcome = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(outcome, Exception):
                raise outcome
            self.present.add(video_id)
            return outcome  # type: ignore[return-value]
        if request.kind == "list":
            self.list_calls.append(request.video_id)
            if request.video_id in self.present:
                return {"items": [{"id": f"ITEM-{request.video_id}"}]}
            return {"items": []}
        raise AssertionError(f"unexpected request {request.kind}")


class AddVideosTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.api = FakeApi()
        self.client = YouTubeClient(data_dir=self.tmp.name)
        self.client.INSERT_BACKOFF_SECONDS = 0.0  # no waiting in tests
        self.client._get_service = lambda: self.api.service  # type: ignore[assignment]
        self.client._execute = self.api.execute  # type: ignore[assignment]

    def test_plain_batch_adds_every_video(self) -> None:
        added, failed = self.client.add_videos("PL1", ["v1", "v2"])
        self.assertEqual([e["video_id"] for e in added], ["v1", "v2"])
        self.assertEqual([e["item_id"] for e in added], ["ITEM-v1", "ITEM-v2"])
        self.assertEqual(failed, [])
        self.assertEqual(self.api.list_calls, [])  # no membership checks needed

    def test_transient_409_right_after_playlist_creation_is_retried(self) -> None:
        # What actually happens in the wild: the very first insert(s) into a
        # freshly created playlist answer 409 although the video is not in it.
        self.api.script("v1", conflict(), conflict(), {"id": "ITEM-v1"})
        added, failed = self.client.add_videos("PL1", ["v1"])
        self.assertEqual(added, [{"video_id": "v1", "item_id": "ITEM-v1"}])
        self.assertEqual(failed, [])
        self.assertEqual(self.api.insert_calls, ["v1", "v1", "v1"])
        self.assertEqual(self.api.list_calls, ["v1", "v1"])  # each conflict is verified

    def test_409_for_a_video_that_is_really_in_the_playlist_counts_as_added(self) -> None:
        self.api.present.add("v1")  # e.g. an earlier attempt succeeded but its response was lost
        self.api.script("v1", conflict("videoAlreadyInPlaylist"))
        added, failed = self.client.add_videos("PL1", ["v1"])
        self.assertEqual(added, [{"video_id": "v1", "item_id": "ITEM-v1"}])
        self.assertEqual(failed, [])
        self.assertEqual(self.api.insert_calls, ["v1"])  # not retried: it is already there
        self.assertEqual(self.api.list_calls, ["v1"])

    def test_missing_video_is_reported_failed_and_the_rest_of_the_batch_continues(self) -> None:
        # Deleted or private videos answer 404 videoNotFound: not retried.
        self.api.script("gone", YouTubeError("The playlist or video was not found on YouTube (404).", status=404, reason="videoNotFound"))
        added, failed = self.client.add_videos("PL1", ["gone", "ok"])
        self.assertEqual([e["video_id"] for e in added], ["ok"])
        self.assertEqual([e["video_id"] for e in failed], ["gone"])
        self.assertIn("404", failed[0]["error"])
        self.assertEqual(self.api.insert_calls, ["gone", "ok"])  # nothing retried

    def test_persistent_conflict_gives_up_on_that_video_and_continues(self) -> None:
        self.api.script("stuck", conflict())  # always 409, never in the playlist
        added, failed = self.client.add_videos("PL1", ["stuck", "ok"])
        self.assertEqual(self.client.INSERT_ATTEMPTS, 5)
        self.assertEqual(self.api.insert_calls, ["stuck"] * 5 + ["ok"])
        self.assertEqual(len(self.api.list_calls), 5)
        self.assertEqual([e["video_id"] for e in added], ["ok"])
        self.assertEqual([e["video_id"] for e in failed], ["stuck"])
        self.assertIn("409", failed[0]["error"])

    def test_backend_5xx_and_network_errors_are_retried(self) -> None:
        self.api.script(
            "v1",
            YouTubeError("backend error", status=503, reason="backendError"),
            YouTubeError("YouTube request failed: connection reset"),  # status None
            {"id": "ITEM-v1"},
        )
        added, failed = self.client.add_videos("PL1", ["v1"])
        self.assertEqual(added, [{"video_id": "v1", "item_id": "ITEM-v1"}])
        self.assertEqual(failed, [])
        self.assertEqual(self.api.insert_calls, ["v1", "v1", "v1"])

    def test_other_client_errors_fail_only_that_video(self) -> None:
        self.api.script("bad", YouTubeError("invalid request", status=400, reason="invalidValue"))
        added, failed = self.client.add_videos("PL1", ["bad", "ok"])
        self.assertEqual([e["video_id"] for e in added], ["ok"])
        self.assertEqual([e["video_id"] for e in failed], ["bad"])
        self.assertEqual(self.api.insert_calls, ["bad", "ok"])  # not retried

    def test_duplicate_video_ids_are_inserted_once(self) -> None:
        added, failed = self.client.add_videos("PL1", ["a", "a", "b", ""])
        self.assertEqual(self.api.insert_calls, ["a", "b"])
        self.assertEqual([e["video_id"] for e in added], ["a", "b"])
        self.assertEqual(failed, [])

    def test_quota_error_aborts_the_batch_immediately(self) -> None:
        self.api.script("v1", QuotaExceeded("quota exceeded", status=403, reason="quotaExceeded"))
        with self.assertRaises(QuotaExceeded):
            self.client.add_videos("PL1", ["v1", "v2"])
        self.assertEqual(self.api.insert_calls, ["v1"])

    def test_signin_error_aborts_the_batch_immediately(self) -> None:
        self.api.script("v1", NotSignedIn("signed out", status=401, reason="authError"))
        with self.assertRaises(NotSignedIn):
            self.client.add_videos("PL1", ["v1", "v2"])
        self.assertEqual(self.api.insert_calls, ["v1"])

    def test_backoff_doubles_and_is_capped(self) -> None:
        waits: list[float] = []
        import youtube_university.youtube_api as yt_api

        original_sleep = yt_api.time.sleep
        yt_api.time.sleep = waits.append  # type: ignore[assignment]
        self.addCleanup(lambda: setattr(yt_api.time, "sleep", original_sleep))
        self.client.INSERT_BACKOFF_SECONDS = 1.0
        self.api.script("v1", conflict())  # never resolves -> exhausts all attempts
        self.client.add_videos("PL1", ["v1"])
        self.assertEqual(waits, [1.0, 2.0, 4.0, 8.0])  # then capped at INSERT_BACKOFF_MAX


class ExecuteErrorMappingTests(unittest.TestCase):
    """The raw API error from the bug report is translated with status + reason."""

    def test_already_exists_http_error_keeps_status_and_reason(self) -> None:
        try:
            from googleapiclient.errors import HttpError
        except ImportError:  # pragma: no cover - google libs are in requirements.txt
            self.skipTest("googleapiclient not installed")

        class Resp:
            status = 409
            reason = "Conflict"

            def getheaders(self):
                return {"content-type": "application/json"}

        body = {
            "error": {
                "code": 409,
                "message": "Requested entity already exists",
                "errors": [{"message": "Requested entity already exists", "domain": "global", "reason": "alreadyExists"}],
                "status": "ALREADY_EXISTS",
            }
        }
        error = HttpError(Resp(), json.dumps(body).encode())

        class Request:
            def execute(self):
                raise error

        with tempfile.TemporaryDirectory() as tmp:
            client = YouTubeClient(data_dir=tmp)
            with self.assertRaises(YouTubeError) as ctx:
                client._execute(Request())
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.reason, "alreadyExists")
        self.assertIn("409", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
