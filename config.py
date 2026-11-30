"""Persisted user settings (JSON in the app's data directory)."""
import json
import os
from pathlib import Path

import paths

# Overridable so tests never touch the real file: Overlay() loads and saves settings
# unconditionally, so without an injection point "run the tests" and "overwrite the
# user's tuned font size, window geometry and per-track offsets" are the same action.
CONFIG_PATH = Path(
    os.environ.get("LYRICS_OVERLAY_CONFIG") or paths.data_dir() / "settings.json"
)

DEFAULTS = {
    "font_size": 28,
    "window_x": None,
    "window_y": None,
    "window_w": 900,
    "window_h": 160,
    "locked": False,
    "ink": "white",  # "white" or "black" — flips text, handle, outline and menu
    # Positive = lyrics appear later. Covers audio-output latency and LRC files
    # cut from a different release of the track.
    "offset_ms": 0,
    # Half-width of the correction slider. The narrow default gives a usable
    # resolution; the wide one exists for LRC files timed against another release.
    "offset_range_ms": 1500,
    "track_offsets": {},  # "artist - title" -> ms, overrides offset_ms
    # "artist - title" -> {"id": <lrclib row id> | None}. Which of the candidate
    # records the user picked for that track; None means "none of them fit".
    # Whether a candidate is the right song cannot be decided from metadata, so the
    # answer is the user's and is remembered.
    "match_choices": {},
}

# window_x / window_y default to None but hold ints once placed.
OPTIONAL_INT = {"window_x", "window_y"}


def _acceptable(key, value):
    """Guard against a hand-edited settings.json crashing a console-less launch."""
    if key in OPTIONAL_INT:
        return value is None or isinstance(value, int)
    default = DEFAULTS[key]
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, type(default))


def load():
    data = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(
                    {
                        key: value
                        for key, value in loaded.items()
                        if key in DEFAULTS and _acceptable(key, value)
                    }
                )
        except (OSError, ValueError):
            pass
    return data


def save(data):
    try:
        CONFIG_PATH.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass
