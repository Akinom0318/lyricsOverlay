"""Now-playing source: Windows System Media Transport Controls (SMTC).

Reads whatever Spotify reports to Windows, so the Spotify window can stay
minimised. No OAuth, no API key, works with a free account.
"""
import asyncio
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
)

# Matched as a substring, case-insensitively. The desktop build reports
# "Spotify.exe", but the Microsoft Store build uses a package-family id
# ("SpotifyAB.SpotifyMusic_...!Spotify"), so an exact comparison would silently
# find nothing there.
SPOTIFY_APP_HINT = "spotify"
STATUS_PLAYING = 4

# Built once and reused by the polling thread; see poll().
_loop = None
_manager = None

# Why the last poll returned nothing: "ok", "no-session", or "error: ...".
# Spotify not running, playback handed to another device, and a WinRT failure are
# three different situations that all used to surface as "not playing".
last_status = "no-session"


@dataclass(frozen=True)
class NowPlaying:
    title: str
    artist: str
    album: str
    duration: float       # seconds, 0 if unknown
    position: float       # seconds, already extrapolated to "now"
    playing: bool

    @property
    def key(self):
        return (self.title, self.artist, round(self.duration))


def _seconds(timespan):
    """winrt TimeSpan surfaces as datetime.timedelta."""
    return timespan.total_seconds() if timespan is not None else 0.0


async def _get_manager():
    global _manager
    if _manager is None:
        # A cross-process WinRT call, and the object is built to be held: it tracks
        # session changes itself. Re-requesting it every 700 ms was the widget's
        # largest fixed cost.
        _manager = await SessionManager.request_async()
    return _manager


def matches_spotify(app_id):
    return SPOTIFY_APP_HINT in (app_id or "").casefold()


_running_checked_at = 0.0
_running = False


def spotify_running(ttl=5.0):
    """Is a Spotify process alive? Cached, and only consulted when idle.

    Separates "Spotify is closed" from "Spotify is open but Windows has no media
    session for it" — the second is what happens when playback is on another device.
    """
    global _running_checked_at, _running
    now = time.monotonic()
    if now - _running_checked_at < ttl:
        return _running
    _running_checked_at = now
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Spotify.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        _running = "spotify" in completed.stdout.casefold()
    except (OSError, subprocess.SubprocessError):
        _running = False  # cannot tell; the idle text stays generic either way
    return _running


async def _read_spotify_session():
    manager = await _get_manager()
    session = next(
        (s for s in manager.get_sessions() if matches_spotify(s.source_app_user_model_id)),
        None,
    )
    if session is None:
        return None

    props = await session.try_get_media_properties_async()
    timeline = session.get_timeline_properties()
    playing = session.get_playback_info().playback_status == STATUS_PLAYING

    position = _seconds(timeline.position)
    duration = _seconds(timeline.end_time)

    # SMTC only refreshes `position` on state changes, so advance it ourselves
    # using the timestamp SMTC attached to that reading.
    if playing and timeline.last_updated_time is not None:
        drift = (datetime.now(timezone.utc) - timeline.last_updated_time).total_seconds()
        if 0 <= drift < 30:  # ignore nonsense clocks / very stale readings
            position += drift
    if duration:
        position = min(position, duration)

    return NowPlaying(
        title=props.title or "",
        artist=props.artist or "",
        album=props.album_title or "",
        duration=duration,
        position=max(position, 0.0),
        playing=playing,
    )


def poll():
    """Blocking read of the current Spotify state. None if Spotify isn't running.

    Both globals are touched only by the polling thread, so they need no lock.
    """
    global _loop, _manager, last_status
    try:
        if _loop is None:
            _loop = asyncio.new_event_loop()
        now = _loop.run_until_complete(_read_spotify_session())
    except Exception as error:
        # Session references go stale when Spotify restarts, so drop the cached
        # manager — without this the widget would return None forever.
        _manager = None
        last_status = f"error: {type(error).__name__}: {error}"
        return None
    last_status = "ok" if now else "no-session"
    return now
