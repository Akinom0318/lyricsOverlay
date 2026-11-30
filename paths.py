"""Where the app keeps the files it writes.

Running from source, settings and cache sit next to the code, which keeps a checkout
self-contained. A packaged build cannot do that: PyInstaller's one-file mode unpacks
into a temporary directory and deletes it on exit, so `Path(__file__)` there points
somewhere that will not exist next run — settings and the lyrics cache would be lost
on every launch. Writing next to the .exe is no better, since it may sit somewhere
the user cannot write, such as Program Files.

So a frozen build writes to %LOCALAPPDATA%\\lyricsOverlay instead, which is the
conventional place for this and always writable.
"""
import os
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
APP_NAME = "lyricsOverlay"


def data_dir():
    """Directory for files the app writes. Created if missing."""
    if FROZEN:
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        directory = Path(base) / APP_NAME
    else:
        directory = Path(__file__).parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        # Nothing to be done about it here; the callers all treat a failed read or
        # write as "no settings yet" rather than crashing a console-less launch.
        pass
    return directory
