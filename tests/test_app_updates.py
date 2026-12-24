import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import requests

from youtube_university import app_updates
from youtube_university.app_updates import (
    ReleaseInfo,
    UpdateCheck,
    UpdateError,
    check_for_update,
    download_file,
    fetch_latest_release,
    format_size,
    is_newer,
    launch_installer,
    parse_version,
    pick_installer_asset,
)


class FakeResponse:
    def __init__(self, status=200, data=None, headers=None, chunks=None):
        self.status_code = status
        self._data = data
        self.headers = headers or {}
        self._chunks = chunks or []

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data

    def iter_content(self, chunk_size=1):
        yield from self._chunks

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc
        self.calls = []
        self.headers = {}

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.exc is not None:
            raise self.exc
        return self.response


RELEASE_JSON = {
    "tag_name": "v1.2.0",
    "name": "YouTube University 1.2.0",
    "body": "New stuff\n- Faster searches",
    "html_url": "https://github.com/thfritzmann/youtube-university/releases/tag/v1.2.0",
    "published_at": "2026-12-24T10:00:00Z",
    "assets": [
        {"name": "source.zip", "browser_download_url": "https://example.invalid/source.zip", "size": 1000},
        {"name": "YouTubeUniversity-Setup-1.2.0.exe", "browser_download_url": "https://example.invalid/setup.exe", "size": 55_000_000},
    ],
}


class VersionTests(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("1.0"), (1, 0))
        self.assertEqual(parse_version("release-2.0.1-beta"), (2, 0, 1))
        self.assertEqual(parse_version(""), ())
        self.assertEqual(parse_version("nightly"), ())
        self.assertEqual(parse_version(None), ())

    def test_is_newer(self):
        self.assertTrue(is_newer("1.0.1", "1.0.0"))
        self.assertTrue(is_newer("v2.0", "1.9.9"))
        self.assertTrue(is_newer("1.10.0", "1.9.0"))
        self.assertFalse(is_newer("1.0.0", "1.0.0"))
        self.assertFalse(is_newer("1.0", "1.0.0"))
        self.assertFalse(is_newer("0.9", "1.0"))
        self.assertFalse(is_newer("garbage", "1.0.0"))
        self.assertFalse(is_newer("2.0", "garbage"))

    def test_pick_installer_asset(self):
        assets = RELEASE_JSON["assets"]
        self.assertEqual(pick_installer_asset(assets)["name"], "YouTubeUniversity-Setup-1.2.0.exe")
        self.assertEqual(
            pick_installer_asset([{"name": "portable.exe", "browser_download_url": "x"}])["name"], "portable.exe"
        )
        self.assertIsNone(pick_installer_asset([{"name": "source.zip", "browser_download_url": "x"}]))
        self.assertIsNone(pick_installer_asset([]))

    def test_format_size(self):
        self.assertEqual(format_size(0), "0 B")
        self.assertEqual(format_size(1023), "1023 B")
        self.assertEqual(format_size(55 * 1024 * 1024), "55.0 MB")


class FetchReleaseTests(unittest.TestCase):
    def test_fetch_latest_release(self):
        session = FakeSession(FakeResponse(200, RELEASE_JSON))
        info = fetch_latest_release("thfritzmann/youtube-university", session=session)
        self.assertIsInstance(info, ReleaseInfo)
        self.assertEqual(info.tag, "v1.2.0")
        self.assertEqual(info.version, "1.2.0")
        self.assertEqual(info.installer_name, "YouTubeUniversity-Setup-1.2.0.exe")
        self.assertEqual(info.installer_url, "https://example.invalid/setup.exe")
        self.assertEqual(info.installer_size, 55_000_000)
        self.assertTrue(info.has_installer)
        self.assertIn("Faster searches", info.notes)
        self.assertEqual(session.calls[0][0], "https://api.github.com/repos/thfritzmann/youtube-university/releases/latest")

    def test_fetch_no_releases(self):
        self.assertIsNone(fetch_latest_release("owner/repo", session=FakeSession(FakeResponse(404))))

    def test_fetch_errors(self):
        with self.assertRaises(UpdateError):
            fetch_latest_release("not-a-repo", session=FakeSession(FakeResponse(200, RELEASE_JSON)))
        with self.assertRaises(UpdateError):
            fetch_latest_release("owner/repo", session=FakeSession(FakeResponse(403)))
        with self.assertRaises(UpdateError):
            fetch_latest_release("owner/repo", session=FakeSession(FakeResponse(500)))
        with self.assertRaises(UpdateError):
            fetch_latest_release("owner/repo", session=FakeSession(FakeResponse(200, None)))
        with self.assertRaises(UpdateError):
            fetch_latest_release("owner/repo", session=FakeSession(exc=requests.ConnectionError("offline")))


class CheckForUpdateTests(unittest.TestCase):
    def test_update_available(self):
        session = FakeSession(FakeResponse(200, RELEASE_JSON))
        result = check_for_update("owner/repo", current="1.0.0", session=session)
        self.assertIsInstance(result, UpdateCheck)
        self.assertTrue(result.update_available)
        self.assertEqual(result.latest, "1.2.0")
        self.assertEqual(result.error, "")
        self.assertIsNotNone(result.release)

    def test_up_to_date(self):
        session = FakeSession(FakeResponse(200, RELEASE_JSON))
        result = check_for_update("owner/repo", current="1.2.0", session=session)
        self.assertFalse(result.update_available)
        self.assertEqual(result.error, "")

    def test_no_releases_and_offline_are_reported(self):
        result = check_for_update("owner/repo", current="1.0.0", session=FakeSession(FakeResponse(404)))
        self.assertFalse(result.update_available)
        self.assertIn("No releases", result.error)
        result = check_for_update("owner/repo", current="1.0.0", session=FakeSession(exc=requests.ConnectionError("offline")))
        self.assertFalse(result.update_available)
        self.assertIn("Could not reach GitHub", result.error)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = Path(self.tmp.name) / "sub" / "YouTubeUniversity-Setup-1.2.0.exe"

    def test_download_writes_file_and_reports_progress(self):
        chunks = [b"a" * 100, b"b" * 100, b"c" * 50]
        response = FakeResponse(200, headers={"Content-Length": "250"}, chunks=chunks)
        progress = []
        with mock.patch("youtube_university.app_updates.requests.get", return_value=response) as get:
            path = download_file("https://example.invalid/setup.exe", self.dest, progress=progress.append)
        self.assertEqual(path, self.dest)
        self.assertEqual(self.dest.read_bytes(), b"a" * 100 + b"b" * 100 + b"c" * 50)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], 1.0)
        self.assertFalse(self.dest.with_name(self.dest.name + ".part").exists())
        self.assertEqual(get.call_args.kwargs["stream"], True)

    def test_download_http_error(self):
        with mock.patch("youtube_university.app_updates.requests.get", return_value=FakeResponse(404)):
            with self.assertRaises(UpdateError):
                download_file("https://example.invalid/setup.exe", self.dest)
        self.assertFalse(self.dest.exists())

    def test_download_cancelled(self):
        cancel = threading.Event()
        cancel.set()
        response = FakeResponse(200, headers={"Content-Length": "10"}, chunks=[b"x" * 5, b"y" * 5])
        with mock.patch("youtube_university.app_updates.requests.get", return_value=response):
            with self.assertRaises(UpdateError) as ctx:
                download_file("https://example.invalid/setup.exe", self.dest, cancel=cancel)
        self.assertIn("cancelled", str(ctx.exception).lower())
        self.assertFalse(self.dest.exists())

    def test_download_network_error(self):
        with mock.patch("youtube_university.app_updates.requests.get", side_effect=requests.ConnectionError("down")):
            with self.assertRaises(UpdateError):
                download_file("https://example.invalid/setup.exe", self.dest)

    def test_launch_installer(self):
        with self.assertRaises(UpdateError):
            launch_installer(Path(self.tmp.name) / "missing.exe")
        fake = Path(self.tmp.name) / "setup.exe"
        fake.write_bytes(b"MZ")
        with mock.patch("youtube_university.app_updates.subprocess.Popen") as popen:
            launch_installer(fake)
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0], [str(fake)])


if __name__ == "__main__":
    unittest.main()
