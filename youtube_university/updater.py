"""Background scheduler that keeps playlists fresh.

``AutoUpdater`` is a daemon thread started by the GUI (or an embedder). Every
poll interval it checks whether any auto-updating playlist is due and, if so,
runs the engine's update pass. It never overlaps a manual GUI operation:
if the engine's operation lock is held, the cycle is skipped.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Callable, Optional

from .models import parse_iso, utc_now
from .playlist_engine import PlaylistEngine

log = logging.getLogger(__name__)

#: event callback: ``(level, message)`` where level is "info" | "progress" | "error"
EventFn = Callable[[str, str], None]


def next_due_time(records: list) -> Optional[datetime]:
    """Earliest ``next_update_at`` among records with auto-update enabled."""
    due: Optional[datetime] = None
    for record in records:
        if not getattr(record, "auto_update", False):
            continue
        when = parse_iso(getattr(record, "next_update_at", ""))
        if when is not None and (due is None or when < due):
            due = when
    return due


def describe_next_due(due: Optional[datetime], now: Optional[datetime] = None) -> str:
    if due is None:
        return "no scheduled updates"
    now = now or utc_now()
    delta = due - now
    if delta.total_seconds() <= 0:
        return "due now"
    total_minutes = int(delta.total_seconds() // 60)
    days, rem_minutes = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rem_minutes, 60)
    if days:
        return f"next check in {days}d {hours}h"
    if hours:
        return f"next check in {hours}h {minutes}m"
    return f"next check in {max(1, minutes)}m"


def humanize_delta(delta: timedelta) -> str:
    total_minutes = int(max(0, delta.total_seconds()) // 60)
    days, rem_minutes = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rem_minutes, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{max(1, minutes)}m"


class AutoUpdater(threading.Thread):
    """Daemon thread that periodically updates due playlists."""

    def __init__(
        self,
        engine: PlaylistEngine,
        on_event: Optional[EventFn] = None,
        poll_seconds: float = 45.0,
        initial_delay: float = 2.5,
    ):
        super().__init__(name="YouTubeUniversity-AutoUpdater", daemon=True)
        self.engine = engine
        self.on_event = on_event
        self.poll_seconds = max(10.0, float(poll_seconds))
        self.initial_delay = max(0.0, float(initial_delay))
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self.last_tick_at: Optional[datetime] = None
        self.last_error: str = ""
        self._first_tick = True

    # -- control -----------------------------------------------------------
    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()

    def wake(self) -> None:
        """Ask the loop to re-evaluate now (e.g. after settings changed)."""
        self._wake.set()

    def _emit(self, level: str, message: str) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(level, message)
        except Exception:  # pragma: no cover - UI callback problems
            log.exception("AutoUpdater event callback failed")

    # -- loop ----------------------------------------------------------------
    def run(self) -> None:  # pragma: no cover - timing based
        if self._stop_event.wait(self.initial_delay):
            return
        while not self._stop_event.is_set():
            try:
                self._tick()
                self.last_error = ""
            except Exception as exc:  # keep the daemon alive no matter what
                self.last_error = str(exc)
                log.exception("Auto-update cycle failed")
                self._emit("error", f"Auto-update cycle failed: {exc}")
            self._wake.wait(self.poll_seconds)
            self._wake.clear()

    def _tick(self) -> None:
        self.last_tick_at = utc_now()
        settings = self.engine.settings or {}
        if not settings.get("auto_update_enabled", True):
            return
        if self._first_tick:
            self._first_tick = False
            if not settings.get("auto_update_on_launch", True):
                return
        records = self.engine.storage.list_playlists()
        due = [r for r in records if r.is_due()]
        if not due:
            return
        # Do not compete with a manual operation that is driving Chrome.
        if not self.engine.op_lock.acquire(blocking=False):
            log.debug("Auto-update skipped: engine busy")
            return
        try:
            self._emit("info", f"Auto-update: {len(due)} playlist(s) due - starting.")
            report = self.engine.update_all(only_due=True, on_progress=self._on_progress)
            for item in report.get("updated", []):
                if item.get("added"):
                    self._emit(
                        "info",
                        f"Auto-update: added {item['added']} new video(s) to “{item['name']}”.",
                    )
                else:
                    self._emit("info", f"Auto-update: “{item['name']}” is up to date.")
            for item in report.get("errors", []):
                self._emit("error", f"Auto-update failed for “{item['name']}”: {item['error']}")
        finally:
            self.engine.op_lock.release()

    def _on_progress(self, stage: str, message: str, fraction: float) -> None:
        if stage in ("done", "update"):
            self._emit("progress", message)
