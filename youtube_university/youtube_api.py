"""Google sign-in and YouTube Data API operations.

Sign-in uses Google's official OAuth 2.0 "installed app" flow: the user
approves access in their normal browser and the refresh token is stored in
``data/token.json``. Playlist writes (create, insert, delete) use the
``youtube`` scope and act on the signed-in user's own channel.

The heavy Google client libraries are imported lazily so the rest of the app
(textbook search, scraping, local playlists) works without them.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import config

log = logging.getLogger(__name__)

SCOPES = list(config.YOUTUBE_SCOPES)
VALID_PRIVACY = ("private", "unlisted", "public")


class YouTubeError(RuntimeError):
    """Base class for YouTube API problems.

    ``status`` is the HTTP status code when the request reached YouTube and
    ``reason`` the machine-readable reason from the API error body (for
    example ``409`` / ``"alreadyExists"``). Both are ``None`` / ``""`` for
    network failures where no response was received.
    """

    def __init__(self, message: str = "", *, status: Optional[int] = None, reason: str = ""):
        super().__init__(message)
        self.status = status
        self.reason = reason


class NotSignedIn(YouTubeError):
    """No usable Google credentials - the user must sign in again."""


class ClientSecretMissing(YouTubeError):
    """The Google OAuth client secret JSON has not been installed yet."""


class QuotaExceeded(YouTubeError):
    """The daily YouTube Data API quota is exhausted."""


def _require_libs() -> None:
    try:
        import google_auth_oauthlib.flow  # noqa: F401
        import googleapiclient.discovery  # noqa: F401
        import google.auth.transport.requests  # noqa: F401
        import google.oauth2.credentials  # noqa: F401
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise YouTubeError(
            "Google API libraries are missing. Run: pip install -r requirements.txt"
        ) from exc


class YouTubeClient:
    """Thin wrapper around the YouTube Data API for one signed-in user."""

    def __init__(
        self,
        data_dir: Path | str | None = None,
        settings: Optional[dict[str, Any]] = None,
        token_file: Path | str | None = None,
        client_secret: Path | str | None = None,
    ):
        self.data_dir = Path(data_dir) if data_dir else config.DATA_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.token_file = Path(token_file) if token_file else self.data_dir / "token.json"
        self._settings = settings
        self._client_secret = Path(client_secret) if client_secret else None
        self._creds: Any = None
        self._service: Any = None
        self._channel: Optional[dict[str, Any]] = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Credentials
    # ------------------------------------------------------------------
    def _current_settings(self) -> dict[str, Any]:
        if self._settings is not None:
            return self._settings
        return config.load_settings(self.data_dir)

    def find_client_secret(self) -> Optional[Path]:
        explicit = str(self._client_secret) if self._client_secret else str(
            self._current_settings().get("client_secret_path") or ""
        )
        return config.find_client_secret(explicit or None)

    def has_client_secret(self) -> bool:
        return self.find_client_secret() is not None

    def _write_token(self, creds: Any) -> None:
        tmp = self.token_file.with_name(self.token_file.name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(creds.to_json())
            tmp.replace(self.token_file)
        except OSError as exc:  # pragma: no cover - disk problems
            log.warning("Could not save Google token: %s", exc)

    def _load_token(self) -> Any:
        if not self.token_file.is_file():
            return None
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials

            creds = Credentials.from_authorized_user_file(str(self.token_file), SCOPES)
        except Exception as exc:  # corrupt token file / missing libs
            log.warning("Could not read saved Google token: %s", exc)
            return None
        if creds is None:
            return None
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                self._write_token(creds)
            except Exception as exc:
                log.warning("Google token refresh failed: %s", exc)
                return None
        if not creds.valid:
            return None
        return creds

    def _credentials(self) -> Any:
        with self._lock:
            if self._creds is not None:
                return self._creds
            _require_libs()
            self._creds = self._load_token()
            return self._creds

    def is_signed_in(self) -> bool:
        """True when a usable (possibly refreshed) token is available."""
        try:
            return self._credentials() is not None
        except YouTubeError:
            return False

    def sign_in(self, open_browser: bool = True, port: int = 0, timeout_seconds: int = 300) -> dict[str, Any]:
        """Run the OAuth browser flow and return the signed-in channel's info."""
        _require_libs()
        from google_auth_oauthlib.flow import InstalledAppFlow

        secret = self.find_client_secret()
        if secret is None:
            raise ClientSecretMissing(
                "Google OAuth client secret not found. Follow docs/GOOGLE_SETUP.md, then save the "
                "downloaded client_secret_*.json in the YouTube University folder."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
        creds = flow.run_local_server(
            port=port or 0,
            open_browser=open_browser,
            access_type="offline",
            prompt="consent",
            timeout_seconds=timeout_seconds,
            authorization_prompt_message="Opening your browser to sign in to Google…",
            success_message="YouTube University is signed in. You can close this tab.",
        )
        with self._lock:
            self._creds = creds
            self._service = None
            self._channel = None
            self._write_token(creds)
        return self.get_channel_info(force=True)

    def sign_out(self) -> None:
        with self._lock:
            self._creds = None
            self._service = None
            self._channel = None
            try:
                self.token_file.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:  # pragma: no cover
                log.warning("Could not delete token file: %s", exc)

    # ------------------------------------------------------------------
    # Service plumbing
    # ------------------------------------------------------------------
    def _get_service(self) -> Any:
        with self._lock:
            if self._service is not None:
                return self._service
            creds = self._credentials()
            if creds is None:
                raise NotSignedIn(
                    "Not signed in to Google. Click 'Sign in with Google' to connect your YouTube account."
                )
            from googleapiclient.discovery import build

            self._service = build("youtube", "v3", credentials=creds, cache_discovery=False)
            return self._service

    def _execute(self, request: Any) -> dict[str, Any]:
        """Execute an API request, translating errors into friendly exceptions."""
        from googleapiclient.errors import HttpError

        with self._lock:
            try:
                return request.execute()
            except HttpError as exc:
                status = getattr(exc.resp, "status", None)
                raw = exc.content
                content = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                reason = ""
                try:
                    reason = json.loads(content)["error"]["errors"][0]["reason"]
                except Exception:
                    pass
                if status == 401 or reason in ("authError", "unauthorized"):
                    raise NotSignedIn(
                        "Your Google sign-in has expired or was revoked. Please sign in again.",
                        status=status, reason=reason,
                    ) from exc
                if status == 403 and reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"):
                    raise QuotaExceeded(
                        "YouTube Data API quota exceeded for today. Try again tomorrow or request a quota "
                        "increase in Google Cloud Console.",
                        status=status, reason=reason,
                    ) from exc
                if status == 403:
                    raise YouTubeError(
                        "YouTube refused the request (403). Check that the YouTube Data API v3 is enabled "
                        f"for your Google Cloud project. Details: {content[:240]}",
                        status=status, reason=reason,
                    ) from exc
                if status == 404:
                    raise YouTubeError(
                        "The playlist or video was not found on YouTube (404).",
                        status=status, reason=reason,
                    ) from exc
                raise YouTubeError(
                    f"YouTube API error ({status}): {content[:300]}", status=status, reason=reason
                ) from exc
            except Exception as exc:  # network failures etc.
                if isinstance(exc, YouTubeError):
                    raise
                raise YouTubeError(f"YouTube request failed: {exc}") from exc

    # ------------------------------------------------------------------
    # Channel
    # ------------------------------------------------------------------
    def get_channel_info(self, force: bool = False) -> dict[str, Any]:
        """Return ``{id, title, thumbnail, url}`` for the signed-in channel."""
        with self._lock:
            if self._channel is not None and not force:
                return dict(self._channel)
            service = self._get_service()
            response = self._execute(
                service.channels().list(part="snippet,contentDetails", mine=True, maxResults=1)
            )
            items = response.get("items") or []
            if not items:
                raise YouTubeError(
                    "The signed-in Google account has no YouTube channel. Create one at youtube.com first."
                )
            item = items[0]
            snippet = item.get("snippet") or {}
            thumbs = snippet.get("thumbnails") or {}
            thumb = (thumbs.get("default") or thumbs.get("medium") or {}).get("url", "")
            channel_id = item.get("id", "")
            self._channel = {
                "id": channel_id,
                "title": snippet.get("title", ""),
                "thumbnail": thumb,
                "url": f"https://www.youtube.com/channel/{channel_id}" if channel_id else "",
            }
            return dict(self._channel)

    # ------------------------------------------------------------------
    # Playlists
    # ------------------------------------------------------------------
    def create_playlist(self, title: str, description: str = "", privacy: str = "unlisted") -> str:
        """Create an empty playlist and return its YouTube playlist ID."""
        title = " ".join(str(title or "").split())[:150] or "YouTube University playlist"
        privacy = privacy if privacy in VALID_PRIVACY else "private"
        service = self._get_service()
        body = {
            "snippet": {"title": title, "description": str(description or "")[:5000]},
            "status": {"privacyStatus": privacy},
        }
        response = self._execute(service.playlists().insert(part="snippet,status", body=body))
        playlist_id = response.get("id")
        if not playlist_id:
            raise YouTubeError("YouTube did not return a playlist ID.")
        return str(playlist_id)

    #: Attempts per video when YouTube answers a playlist insert with a
    #: transient conflict / backend error, and the starting backoff.
    INSERT_ATTEMPTS = 5
    INSERT_BACKOFF_SECONDS = 1.0
    INSERT_BACKOFF_MAX = 8.0

    def add_videos(self, playlist_id: str, video_ids: list[str]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """Insert videos into a playlist (one API call per video).

        Returns ``(added, failed)`` where each entry is
        ``{"video_id", "item_id"}`` / ``{"video_id", "error"}``. Quota and
        sign-in errors abort immediately (:class:`QuotaExceeded`,
        :class:`NotSignedIn`); a video that cannot be added is reported in
        ``failed`` so the rest of the batch still goes through.

        Right after ``playlists.insert`` YouTube intermittently answers
        ``409 ALREADY_EXISTS`` to the first insert(s) even though the video is
        not in the playlist yet. Every conflict is therefore checked against
        the playlist (1 quota unit) and, if the video really is absent,
        retried with exponential backoff. A conflict for a video that *is* in
        the playlist (e.g. a previous attempt succeeded but its response was
        lost) counts as added.
        """
        service = self._get_service()
        added: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []
        seen: set[str] = set()
        for video_id in video_ids:
            if not video_id or video_id in seen:
                continue
            seen.add(video_id)
            item_id, error = self._insert_playlist_item(service, playlist_id, video_id)
            if item_id is not None:
                added.append({"video_id": video_id, "item_id": item_id})
            else:
                failed.append({"video_id": video_id, "error": error or "Could not add the video."})
        return added, failed

    def _insert_playlist_item(
        self, service: Any, playlist_id: str, video_id: str
    ) -> tuple[Optional[str], str]:
        """Insert one video; return ``(item_id, error)``.

        ``item_id`` is ``None`` when the video could not be added. Raises
        :class:`QuotaExceeded` / :class:`NotSignedIn` immediately.
        """
        body = {
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        }
        delay = self.INSERT_BACKOFF_SECONDS
        last_error = ""
        for attempt in range(1, self.INSERT_ATTEMPTS + 1):
            try:
                response = self._execute(service.playlistItems().insert(part="snippet", body=body))
                return str(response.get("id") or ""), ""
            except (QuotaExceeded, NotSignedIn):
                raise
            except YouTubeError as exc:
                last_error = str(exc)
                if exc.status == 409:
                    existing = self._playlist_item_id(service, playlist_id, video_id)
                    if existing is not None:
                        log.info("Video %s is already in playlist %s - treating it as added.", video_id, playlist_id)
                        return existing, ""
                    # Not in the playlist yet: transient conflict (common right after
                    # playlists.insert). Back off and try again.
                elif exc.status == 404 or exc.reason == "videoNotFound":
                    return None, last_error  # deleted / private video: cannot be added
                elif exc.status is not None and exc.status < 500:
                    return None, last_error  # permanent error for this particular video
                # 5xx responses and network failures fall through to the retry below.
                if attempt < self.INSERT_ATTEMPTS:
                    log.info(
                        "Adding video %s to playlist %s failed (%s); retrying in %.0fs (attempt %d/%d).",
                        video_id, playlist_id, last_error[:160], delay, attempt, self.INSERT_ATTEMPTS,
                    )
                    time.sleep(delay)
                    delay = min(delay * 2, self.INSERT_BACKOFF_MAX)
        return None, last_error

    def _playlist_item_id(self, service: Any, playlist_id: str, video_id: str) -> Optional[str]:
        """Return the playlist item id if ``video_id`` is in the playlist, else ``None`` (1 quota unit)."""
        try:
            response = self._execute(
                service.playlistItems().list(part="id", playlistId=playlist_id, videoId=video_id, maxResults=1)
            )
        except (QuotaExceeded, NotSignedIn):
            raise
        except YouTubeError as exc:
            log.debug("Could not check playlist %s for video %s: %s", playlist_id, video_id, exc)
            return None
        items = response.get("items") or []
        if items:
            return str(items[0].get("id") or "")
        return None

    def list_playlist_items(self, playlist_id: str) -> list[dict[str, Any]]:
        """Return all items of a playlist: ``[{item_id, video_id, title, position}]``."""
        service = self._get_service()
        items: list[dict[str, Any]] = []
        page_token: Optional[str] = None
        while True:
            params: dict[str, Any] = {
                "part": "id,snippet,contentDetails",
                "playlistId": playlist_id,
                "maxResults": 50,
            }
            if page_token:
                params["pageToken"] = page_token
            response = self._execute(service.playlistItems().list(**params))
            for item in response.get("items") or []:
                snippet = item.get("snippet") or {}
                resource = snippet.get("resourceId") or {}
                items.append({
                    "item_id": str(item.get("id") or ""),
                    "video_id": str(resource.get("videoId") or ""),
                    "title": str(snippet.get("title") or ""),
                    "position": int(snippet.get("position") or 0),
                })
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return items

    def delete_playlist_item(self, item_id: str) -> None:
        service = self._get_service()
        self._execute(service.playlistItems().delete(id=item_id))

    def update_playlist(
        self,
        playlist_id: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        privacy: Optional[str] = None,
    ) -> None:
        service = self._get_service()
        current = self._execute(service.playlists().list(part="snippet,status", id=playlist_id))
        items = current.get("items") or []
        if not items:
            raise YouTubeError(f"Playlist {playlist_id} was not found on YouTube.")
        snippet = dict(items[0].get("snippet") or {})
        status = dict(items[0].get("status") or {})
        if title is not None:
            snippet["title"] = title[:150]
        if description is not None:
            snippet["description"] = description[:5000]
        if privacy is not None and privacy in VALID_PRIVACY:
            status["privacyStatus"] = privacy
        self._execute(
            service.playlists().update(
                part="snippet,status", body={"id": playlist_id, "snippet": snippet, "status": status}
            )
        )

    def delete_playlist(self, playlist_id: str) -> None:
        service = self._get_service()
        self._execute(service.playlists().delete(id=playlist_id))

    def playlist_exists(self, playlist_id: str) -> bool:
        service = self._get_service()
        response = self._execute(service.playlists().list(part="id", id=playlist_id))
        return bool(response.get("items"))

    def list_my_playlists(self, max_results: int = 50) -> list[dict[str, Any]]:
        """List the signed-in user's playlists: ``[{id, title, privacy, item_count}]``."""
        service = self._get_service()
        response = self._execute(
            service.playlists().list(
                part="snippet,contentDetails,status", mine=True, maxResults=max(1, min(max_results, 50))
            )
        )
        out: list[dict[str, Any]] = []
        for item in response.get("items") or []:
            snippet = item.get("snippet") or {}
            content = item.get("contentDetails") or {}
            out.append({
                "id": str(item.get("id") or ""),
                "title": str(snippet.get("title") or ""),
                "privacy": str((item.get("status") or {}).get("privacyStatus") or ""),
                "item_count": int(content.get("itemCount") or 0),
            })
        return out
