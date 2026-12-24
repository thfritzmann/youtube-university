"""Telegram notifications for playlist updates.

Whenever the playlist engine adds videos to a playlist (a new playlist is
built, or a living playlist is refreshed with new videos) it calls
:func:`notify_playlist_update`. The message goes through the Telegram Bot API
(``sendMessage``) using a bot token from @BotFather and the recipient's chat ID.

The bot token is a secret: it is stored in the user's local settings
(``settings.json`` / ``telegram_bot_token``), never in the source code, and is
masked in logs and CLI output. Notifications are strictly best effort - a
Telegram failure is logged and never interrupts a playlist update.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

import requests

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096  # Telegram's limit for a single text message
REQUEST_TIMEOUT = 15

TEST_MESSAGE = (
    "YouTube University: Telegram notifications are working. "
    "You will get a message here whenever new videos are added to your playlists."
)


class TelegramError(RuntimeError):
    """A Telegram Bot API request failed."""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def is_configured(settings: dict[str, Any]) -> bool:
    """True when notifications are switched on and a token + chat ID are set."""
    if not settings or not settings.get("telegram_notifications", True):
        return False
    return bool(
        str(settings.get("telegram_bot_token") or "").strip()
        and str(settings.get("telegram_chat_id") or "").strip()
    )


def mask_token(token: Any) -> str:
    """Mask a bot token for logs and CLI output: ``123456:ABC...`` -> ``123456:••••••``."""
    text = str(token or "").strip()
    if not text:
        return ""
    head, sep, _tail = text.partition(":")
    if sep and head.isdigit() and len(head) <= 12:
        return f"{head}:••••••"
    return "••••••"


def _sanitize(text: str, token: str) -> str:
    """Remove the bot token from an error message (requests puts the URL in exceptions)."""
    if token:
        text = text.replace(token, mask_token(token))
    return text


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------
def send_message(
    bot_token: str,
    chat_id: str,
    text: str,
    *,
    session: Any = None,
    api_base: str = API_BASE,
    timeout: float = REQUEST_TIMEOUT,
) -> dict[str, Any]:
    """Send a plain-text Telegram message; return the Bot API response.

    Raises :class:`TelegramError` with a readable (token-free) reason on failure.
    """
    bot_token = str(bot_token or "").strip()
    chat_id = str(chat_id or "").strip()
    if not bot_token or not chat_id:
        raise TelegramError("Telegram bot token and chat ID are both required.")
    body = str(text or "").strip()
    if not body:
        raise TelegramError("Nothing to send (empty message).")
    if len(body) > MAX_MESSAGE_LENGTH:
        body = body[: MAX_MESSAGE_LENGTH - 1].rstrip() + "…"
    url = f"{api_base.rstrip('/')}/bot{bot_token}/sendMessage"
    payload = {"chat_id": chat_id, "text": body, "disable_web_page_preview": True}
    sender = session if session is not None else requests
    try:
        response = sender.post(url, json=payload, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - requests raises many subclasses
        raise TelegramError(f"Could not reach Telegram ({_sanitize(str(exc), bot_token)[:240]})") from None
    try:
        data = response.json()
    except ValueError:
        data = None
    if getattr(response, "status_code", 0) != 200 or not (isinstance(data, dict) and data.get("ok")):
        description = ""
        if isinstance(data, dict):
            description = str(data.get("description") or "")
        if not description:
            description = f"HTTP {getattr(response, 'status_code', '?')}"
        raise TelegramError(f"Telegram refused the message: {description}")
    return data


def send_test_message(
    bot_token: str, chat_id: str, text: Optional[str] = None, *, session: Any = None
) -> tuple[bool, str]:
    """Send a test message; return ``(ok, detail)`` (detail is the error text on failure)."""
    try:
        send_message(bot_token, chat_id, text or TEST_MESSAGE, session=session)
    except TelegramError as exc:
        return False, str(exc)
    return True, "sent"


# ---------------------------------------------------------------------------
# Playlist update messages
# ---------------------------------------------------------------------------
def playlist_url(record: Any) -> str:
    """YouTube URL of a published playlist, or '' for local-only ones."""
    yt_id = str(getattr(record, "youtube_playlist_id", "") or "").strip()
    return f"https://www.youtube.com/playlist?list={yt_id}" if yt_id else ""


def _video_line(index: int, video: Any) -> str:
    title = str(getattr(video, "title", "") or "(untitled)").strip()
    channel = str(getattr(video, "channel", "") or "").strip()
    topic = str(getattr(video, "topic", "") or "").strip()
    video_id = str(getattr(video, "video_id", "") or "").strip()
    line = f"{index}. {title}"
    if channel:
        line += f" — {channel}"
    if topic:
        line += f"  [{topic}]"
    if video_id:
        line += f"\n    https://youtu.be/{video_id}"
    return line


def format_added_message(record: Any, videos: Sequence[Any], *, created: bool = False) -> str:
    """Build the Telegram text for videos that were just added to ``record``.

    Keeps the message within Telegram's 4096-character limit: long lists end
    with "… and N more videos" and the playlist link stays at the bottom.
    """
    name = str(getattr(record, "name", "") or "Playlist").strip() or "Playlist"
    videos = list(videos or [])
    count = len(videos)
    if created:
        header = f"▶ YouTube University — new playlist “{name}” with {count} video{'s' if count != 1 else ''}"
    else:
        header = f"▶ YouTube University — {count} new video{'s' if count != 1 else ''} added to “{name}”"
    footer: list[str] = []
    url = playlist_url(record)
    if url:
        footer = ["", f"Open the playlist: {url}"]

    def assemble(shown: int) -> str:
        lines = [header, ""]
        lines.extend(_video_line(idx, video) for idx, video in enumerate(videos[:shown], 1))
        hidden = count - shown
        if hidden:
            lines.append(f"… and {hidden} more video{'s' if hidden != 1 else ''}")
        lines.extend(footer)
        return "\n".join(lines)

    for shown in range(count, -1, -1):
        text = assemble(shown)
        if len(text) <= MAX_MESSAGE_LENGTH:
            return text
    return header[:MAX_MESSAGE_LENGTH]  # pragma: no cover - header + footer always fit


def notify_playlist_update(
    settings: dict[str, Any],
    record: Any,
    videos: Sequence[Any],
    *,
    created: bool = False,
    session: Any = None,
) -> bool:
    """Send a Telegram message about newly added videos.

    Returns True when a message was sent, False when Telegram is not configured
    or the request failed. Never raises: notifications are best effort.
    """
    if not videos or not is_configured(settings):
        return False
    token = str(settings.get("telegram_bot_token") or "").strip()
    chat_id = str(settings.get("telegram_chat_id") or "").strip()
    text = format_added_message(record, videos, created=created)
    try:
        send_message(token, chat_id, text, session=session)
    except TelegramError as exc:
        log.warning("Telegram notification for “%s” failed: %s", getattr(record, "name", ""), exc)
        return False
    except Exception:  # noqa: BLE001 - never let notifications break playlist writes
        log.warning("Telegram notification for “%s” failed unexpectedly", getattr(record, "name", ""), exc_info=True)
        return False
    log.info("Telegram notification sent for “%s” (%d video(s)).", getattr(record, "name", ""), len(videos))
    return True
