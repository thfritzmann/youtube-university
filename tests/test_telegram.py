"""Telegram notifications: configuration, Bot API calls and message formatting.

No network is used: a fake session stands in for ``requests``.
"""

from __future__ import annotations

import unittest

from youtube_university import telegram
from youtube_university.models import PlaylistRecord, Video

TOKEN = "123456789:TEST-token-not-real"
CHAT_ID = "9250414461"
SETTINGS = {"telegram_bot_token": TOKEN, "telegram_chat_id": CHAT_ID, "telegram_notifications": True}


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, json_error: bool = False):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, response=None, exc: Exception | None = None):
        self.response = response if response is not None else FakeResponse(payload={"ok": True, "result": {}})
        self.exc = exc
        self.calls: list[dict] = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if self.exc is not None:
            raise self.exc
        return self.response


def make_record(name: str = "Organic Chemistry — Video Companion", yt_id: str = "PLabc123") -> PlaylistRecord:
    return PlaylistRecord(name=name, youtube_playlist_id=yt_id)


def make_video(idx: int, title: str | None = None) -> Video:
    return Video(
        video_id=f"vid{idx:04d}",
        title=title or f"Organic Chemistry Lecture {idx}",
        channel=f"Channel {idx}",
        topic="Organic Chemistry",
    )


class ConfigurationTests(unittest.TestCase):
    def test_is_configured_requires_token_and_chat_id(self):
        self.assertTrue(telegram.is_configured(SETTINGS))
        self.assertFalse(telegram.is_configured({}))
        self.assertFalse(telegram.is_configured({"telegram_bot_token": TOKEN}))
        self.assertFalse(telegram.is_configured({"telegram_chat_id": CHAT_ID}))
        self.assertFalse(telegram.is_configured({"telegram_bot_token": "  ", "telegram_chat_id": CHAT_ID}))
        self.assertFalse(telegram.is_configured({**SETTINGS, "telegram_notifications": False}))
        # notifications default to on when the flag is absent
        self.assertTrue(telegram.is_configured({"telegram_bot_token": TOKEN, "telegram_chat_id": CHAT_ID}))

    def test_mask_token_hides_the_secret(self):
        self.assertEqual(telegram.mask_token(TOKEN), "123456789:••••••")
        self.assertEqual(telegram.mask_token(""), "")
        self.assertEqual(telegram.mask_token("not-a-token"), "••••••")
        self.assertNotIn("TEST-token", telegram.mask_token(TOKEN))


class SendMessageTests(unittest.TestCase):
    def test_successful_send_uses_bot_api_endpoint(self):
        session = FakeSession(FakeResponse(payload={"ok": True, "result": {"message_id": 7}}))
        result = telegram.send_message(TOKEN, CHAT_ID, "hello", session=session)
        self.assertEqual(result["result"]["message_id"], 7)
        self.assertEqual(len(session.calls), 1)
        call = session.calls[0]
        self.assertEqual(call["url"], f"https://api.telegram.org/bot{TOKEN}/sendMessage")
        self.assertEqual(call["json"]["chat_id"], CHAT_ID)
        self.assertEqual(call["json"]["text"], "hello")
        self.assertTrue(call["json"]["disable_web_page_preview"])
        self.assertEqual(call["timeout"], telegram.REQUEST_TIMEOUT)

    def test_api_error_description_is_reported(self):
        session = FakeSession(FakeResponse(400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}))
        with self.assertRaises(telegram.TelegramError) as ctx:
            telegram.send_message(TOKEN, CHAT_ID, "hello", session=session)
        self.assertIn("chat not found", str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_non_json_error_falls_back_to_status_code(self):
        session = FakeSession(FakeResponse(502, json_error=True))
        with self.assertRaises(telegram.TelegramError) as ctx:
            telegram.send_message(TOKEN, CHAT_ID, "hello", session=session)
        self.assertIn("HTTP 502", str(ctx.exception))

    def test_network_errors_never_leak_the_token(self):
        # requests puts the request URL (which contains the bot token) in its error text
        exc = ConnectionError(f"HTTPSConnectionPool(host='api.telegram.org'): Max retries exceeded with url: /bot{TOKEN}/sendMessage")
        session = FakeSession(exc=exc)
        with self.assertRaises(telegram.TelegramError) as ctx:
            telegram.send_message(TOKEN, CHAT_ID, "hello", session=session)
        message = str(ctx.exception)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn("TEST-token", message)
        self.assertIn("123456789:••••••", message)
        self.assertIn("Could not reach Telegram", message)

    def test_input_validation(self):
        session = FakeSession()
        for token, chat_id, text in [("", CHAT_ID, "x"), (TOKEN, "", "x"), (TOKEN, CHAT_ID, "   ")]:
            with self.assertRaises(telegram.TelegramError):
                telegram.send_message(token, chat_id, text, session=session)
        self.assertEqual(session.calls, [])

    def test_overlong_text_is_truncated_to_telegrams_limit(self):
        session = FakeSession()
        telegram.send_message(TOKEN, CHAT_ID, "x" * 5000, session=session)
        sent = session.calls[0]["json"]["text"]
        self.assertEqual(len(sent), telegram.MAX_MESSAGE_LENGTH)
        self.assertTrue(sent.endswith("…"))

    def test_send_test_message_reports_ok_and_errors(self):
        ok, _detail = telegram.send_test_message(TOKEN, CHAT_ID, session=FakeSession())
        self.assertTrue(ok)
        ok, detail = telegram.send_test_message(
            TOKEN, CHAT_ID, session=FakeSession(FakeResponse(403, {"ok": False, "description": "Forbidden: bot was blocked by the user"}))
        )
        self.assertFalse(ok)
        self.assertIn("blocked", detail)


class FormattingTests(unittest.TestCase):
    def test_update_message_lists_videos_and_playlist_link(self):
        videos = [
            Video(video_id="aaa111", title="Organic Chemistry - Basic Introduction", channel="The Organic Chemistry Tutor", topic="Organic Chemistry"),
            Video(video_id="bbb222", title="Retrosynthesis Explained", channel="Chem Academy", topic="Organic Synthesis"),
        ]
        text = telegram.format_added_message(make_record(), videos)
        self.assertIn("2 new videos added to “Organic Chemistry — Video Companion”", text)
        self.assertIn("1. Organic Chemistry - Basic Introduction — The Organic Chemistry Tutor  [Organic Chemistry]", text)
        self.assertIn("https://youtu.be/aaa111", text)
        self.assertIn("2. Retrosynthesis Explained — Chem Academy  [Organic Synthesis]", text)
        self.assertIn("https://youtu.be/bbb222", text)
        self.assertIn("Open the playlist: https://www.youtube.com/playlist?list=PLabc123", text)

    def test_created_message_and_singular_wording(self):
        text = telegram.format_added_message(make_record(name="Calculus Companion"), [make_video(1)], created=True)
        self.assertTrue(text.startswith("▶ YouTube University — new playlist “Calculus Companion” with 1 video"))
        text = telegram.format_added_message(make_record(name="Calculus Companion"), [make_video(1)])
        self.assertIn("1 new video added to “Calculus Companion”", text)

    def test_local_playlist_has_no_youtube_link(self):
        text = telegram.format_added_message(make_record(yt_id=""), [make_video(1)])
        self.assertNotIn("youtube.com/playlist", text)
        self.assertNotIn("Open the playlist", text)

    def test_long_lists_are_shortened_but_stay_within_the_limit(self):
        videos = [make_video(i, f"Video number {i} " + "with a fairly long title " * 3) for i in range(1, 121)]
        text = telegram.format_added_message(make_record(), videos)
        self.assertLessEqual(len(text), telegram.MAX_MESSAGE_LENGTH)
        self.assertIn("more videos", text)
        self.assertTrue(text.endswith("list=PLabc123"))
        self.assertNotIn("120. Video number 120", text)

    def test_short_list_is_not_shortened(self):
        text = telegram.format_added_message(make_record(), [make_video(i) for i in range(1, 6)])
        self.assertIn("5. Organic Chemistry Lecture 5", text)
        self.assertNotIn("more videos", text)


class NotifyTests(unittest.TestCase):
    def test_notifies_when_configured(self):
        session = FakeSession()
        sent = telegram.notify_playlist_update(SETTINGS, make_record(), [make_video(1)], session=session)
        self.assertTrue(sent)
        self.assertEqual(len(session.calls), 1)
        self.assertIn("1 new video added", session.calls[0]["json"]["text"])
        self.assertEqual(session.calls[0]["json"]["chat_id"], CHAT_ID)

    def test_does_nothing_when_not_configured_or_no_videos(self):
        session = FakeSession()
        self.assertFalse(telegram.notify_playlist_update({}, make_record(), [make_video(1)], session=session))
        self.assertFalse(telegram.notify_playlist_update({**SETTINGS, "telegram_notifications": False}, make_record(), [make_video(1)], session=session))
        self.assertFalse(telegram.notify_playlist_update(SETTINGS, make_record(), [], session=session))
        self.assertEqual(session.calls, [])

    def test_failures_return_false_and_never_raise(self):
        failing = FakeSession(FakeResponse(500, {"ok": False, "description": "Internal Server Error"}))
        self.assertFalse(telegram.notify_playlist_update(SETTINGS, make_record(), [make_video(1)], session=failing))
        crashing = FakeSession(exc=RuntimeError("boom"))
        self.assertFalse(telegram.notify_playlist_update(SETTINGS, make_record(), [make_video(1)], session=crashing))


if __name__ == "__main__":
    unittest.main()
