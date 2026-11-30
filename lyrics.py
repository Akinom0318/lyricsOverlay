"""Lyrics provider: LRCLIB (free, no API key) + LRC parsing + on-disk cache."""
import hashlib
import json
import re
import time

import requests

import paths

API = "https://lrclib.net"
# LRCLIB asks that clients identify themselves; the project URL lets them tell this
# widget's traffic apart and reach someone if it ever misbehaves.
HEADERS = {
    "User-Agent": "lyricsOverlay/1.0 "
                  "(https://github.com/Akinom0318/lyricsOverlay; desktop lyrics widget)"
}
REQUEST_TIMEOUT = 5  # per request; _find can issue up to five of them

CACHE_DIR = paths.data_dir() / ".cache"
CACHE_VERSION = 8  # bump to invalidate cached files whose shape changed
CACHE_LIMIT = 500  # oldest entries beyond this are pruned
NEGATIVE_TTL = 7 * 24 * 3600  # retry a "no lyrics" result after a week

CACHE_DIR.mkdir(parents=True, exist_ok=True)  # once at import, not per path call


def _sweep_stale_cache():
    """Clear the cache when its version changes.

    Both the file contents and the naming scheme have changed across versions, so
    superseded entries are unreachable rather than merely outdated — without this
    they would sit on disk forever. One marker read, not 200 file reads.
    """
    marker = CACHE_DIR / ".version"
    try:
        if marker.read_text(encoding="utf-8").strip() == str(CACHE_VERSION):
            return
    except OSError:
        pass
    for stale in CACHE_DIR.glob("*.json"):
        try:
            stale.unlink()
        except OSError:
            pass
    try:
        marker.write_text(str(CACHE_VERSION), encoding="utf-8")
    except OSError:
        pass


_sweep_stale_cache()

LRC_LINE = re.compile(r"((?:\[\d+:\d+(?:[.:]\d+)?\])+)(.*)")
LRC_TAG = re.compile(r"\[(\d+):(\d+)(?:[.:](\d+))?\]")


def parse_lrc(text):
    """'[00:19.16] line' -> sorted [(seconds, text), ...]."""
    lines = []
    for raw in text.splitlines():
        match = LRC_LINE.match(raw.strip())
        if not match:
            continue
        stamps, content = match.groups()
        content = content.strip()
        for minutes, seconds, frac in LRC_TAG.findall(stamps):
            at = int(minutes) * 60 + int(seconds)
            if frac:
                at += int(frac) / (10 ** len(frac))
            lines.append((at, content))
    lines.sort(key=lambda item: item[0])
    return lines


def _cache_path(key):
    """A readable filename that is still unique.

    Truncating the readable part alone collided: with a long enough artist+title the
    duration fell off the end, so two releases of the same song shared a file and the
    second one silently read the first one's timings. The digest is taken from the
    untruncated key, so it separates them — and also separates titles that the
    `[^\\w.-]` substitution flattens together ("AC/DC" and "AC_DC").
    """
    raw = f"{key[1]}--{key[0]}--{key[2]}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
    safe = re.sub(r"[^\w.-]", "_", raw)[:90]
    return CACHE_DIR / f"{safe}--{digest}.json"


def _prune_cache():
    """Drop the oldest entries once the directory grows past CACHE_LIMIT."""
    files = list(CACHE_DIR.glob("*.json"))
    if len(files) <= CACHE_LIMIT * 1.2:
        return
    files.sort(key=lambda path: path.stat().st_mtime)
    for stale in files[:-CACHE_LIMIT]:
        try:
            stale.unlink()
        except OSError:
            pass


# Length tolerances, in seconds. Same release; then same song, different release.
SAME_RELEASE = 6
SAME_SONG = 15

MAX_CANDIDATES = 12  # how many alternatives the user can cycle through


def rank_candidates(results, duration):
    """Every plausible record for this track, best first.

    Length is the only signal that survives translation — titles and artists vary by
    language, casing and separators, but seconds do not. It is not evidence of
    *identity*, though: a title-only search for "Desert Sun" returns nine artists and
    the closest by length was the wrong one. Rather than trying to decide that from
    metadata, every plausible record is returned and the user picks.

    Anything beyond SAME_SONG is dropped outright rather than kept as a last resort:
    without that gate a loose search for "Blinding Lights" returns U2's "City of
    Blinding Lights", 53 s longer.

    Ordering: synced lyrics first, then plain, then instrumental rows (which carry no
    lyrics but are a definite answer, not a failure), and within each group the
    closest length wins.
    """

    def gap(record):
        return abs((record.get("duration") or 0) - duration)

    def group(pool):
        if not pool:
            return []
        if not duration:
            return pool
        plausible = [r for r in pool if gap(r) <= SAME_SONG]
        return sorted(plausible, key=gap)

    ordered = []
    seen = set()
    for pool in (
        [r for r in results if r.get("syncedLyrics")],
        [r for r in results if r.get("plainLyrics") and not r.get("syncedLyrics")],
        [r for r in results if r.get("instrumental")
         and not (r.get("syncedLyrics") or r.get("plainLyrics"))],
    ):
        for record in group(pool):
            key = record.get("id")
            if key in seen:
                continue
            seen.add(key)
            ordered.append(record)
    return ordered[:MAX_CANDIDATES]


# How the record was found. Lower tier = more of the metadata had to agree, so the
# odds of having landed on a different release of the track are lower. None of the
# tiers say anything about how accurately the LRC itself was timed.
TIERS = {
    1: "歌名+歌手+專輯+長度",
    2: "歌名+專輯",
    3: "歌名+歌手",
    4: "只比對歌名",
    5: "歌名去後綴後模糊比對",
}
LOOSE_TIER = 4  # at or above this, only the title was matched — warn about it


SUFFIX_NOISE = re.compile(
    r"\s*[-–(\[]\s*(remaster(ed)?|live|radio edit|single version|album version|"
    r"deluxe|bonus track|feat\.?|ft\.?|.{0,20}?\bver\.?)\b.*$",
    re.IGNORECASE,
)


def clean_title(title):
    """Spotify appends things LRCLIB does not store ('- P3R ver.', '- Remastered')."""
    stripped = SUFFIX_NOISE.sub("", title).strip(" -–([")
    return stripped or title


# LRCLIB computes a query it has not seen before and sheds load with 503
# ServerOverloaded when it cannot. So a 503 means "ask again later", not "no such
# song" — but *not* "ask again now". Measured over a cold ladder of 16 distinct
# searches, retrying every 1.2 s took first-pass success from 4/16 to only 6/16,
# and to 10/16 by the third attempt, at ~2.5 s per extra attempt (a 503 takes 1.3 s
# to come back, plus the pause). Built that way a track with two shedding tiers
# took 15 s to show anything. So nothing is retried here; the widget repeats the
# whole lookup on its own schedule (overlay.RETRY_BACKOFF_MS), reaching those tiers
# with nobody waiting on them, and merges whatever they bring.
TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})
RETRY_PAUSE = 1.2
RETRY_BUDGET = 2  # timeouts only; see _request
SEARCH_DEADLINE = 8.0


def _request(path, params, budget, deadline=None):
    """One LRCLIB call, retried while it is worth it. Returns (reached, data).

    `reached` False means the question never got answered — a timeout, a dropped
    connection, or a transient error that outlived the retries. That is not the same
    as an answer of "nothing", and the caller must not record it as one. A 404 is an
    answer: (True, None).

    A transient status gives up immediately — see the note by TRANSIENT_STATUS. A
    dropped connection or timeout is retried once, because that is a local blip
    rather than the server saying no, and those retries come out of `budget`, shared
    across the whole search since each one costs REQUEST_TIMEOUT seconds.

    `deadline` stops a slow spell from stretching one lookup indefinitely.
    """
    for attempt in (0, 1):
        try:
            response = requests.get(
                f"{API}{path}", params=params, headers=HEADERS, timeout=REQUEST_TIMEOUT
            )
        except requests.RequestException:
            if attempt or budget[0] <= 0:
                return False, None
            budget[0] -= 1
        else:
            if response.status_code == 200:
                try:
                    return True, response.json()
                except ValueError:
                    return True, None
            # 404 and friends are answers; a 503 is not, but waiting here for it to
            # pass costs the user more than letting the widget ask again later.
            return response.status_code not in TRANSIENT_STATUS, None
        if deadline is not None and time.monotonic() + RETRY_PAUSE >= deadline:
            return False, None
        time.sleep(RETRY_PAUSE)
    return False, None


def _find(title, artist, album, duration, should_stop=lambda: False):
    """Search LRCLIB strict to loose and keep every plausible record it finds.

    All the searches run — none of them ends the hunt early. A hit that turns out to
    carry no timeline is still a hit worth offering, and stopping at the first one
    meant tracks whose best match is plain-text or instrumental had no synced
    alternative to switch to, even when LRCLIB held one further down the ladder.

    Results stay in the order they were found: strictest query first, and within one
    query synced before plain before instrumental, closest length first. The widget
    picks the default from this list and the user cycles through the rest.

    Returns (candidates, reached_all). Each candidate is tagged with the tier that
    produced it. `reached_all` is False when at least one query never got an answer,
    which makes the whole result provisional: the missing tier may have held the
    only synced record, so it must not be cached as a verdict.

    `should_stop` is checked between attempts so a shutdown does not have to wait out
    every remaining request.
    """
    if not title:
        return [], True  # nothing to search on; SMTC has no metadata yet

    short = clean_title(title)
    attempts = [
        # Exact lookup first; it is the only endpoint that matches on duration.
        ("/api/get", {"artist_name": artist, "track_name": title,
                      "album_name": album or "",
                      "duration": int(duration) if duration else ""}, 1),
        # The album is the signal that actually finds these rows: SMTC reports
        # `SHADOWBRINGERS: FINAL FANTASY XIV Original Soundtrack` and the correct
        # records carry that same string, while the localised artist name matches
        # only the mis-tagged row.
        ("/api/search", {"track_name": title, "album_name": album}, 2),
        ("/api/search", {"track_name": title, "artist_name": artist}, 3),
        ("/api/search", {"track_name": title}, 4),
    ]
    if short != title:
        attempts += [
            ("/api/search", {"track_name": short, "artist_name": artist}, 5),
            ("/api/search", {"track_name": short}, 5),
        ]

    collected = {}  # insertion-ordered: this is the order the UI presents
    budget = [RETRY_BUDGET]
    reached_all = True
    deadline = time.monotonic() + SEARCH_DEADLINE
    for path, params, tier in attempts:
        # An empty artist_name or album_name makes the query identical to the one
        # without it — skip the duplicate rather than paying for it.
        if any(key in params and not params[key]
               for key in ("artist_name", "album_name")):
            continue
        if path == "/api/get" and not artist:
            continue
        if should_stop():
            break

        reached, response = _request(path, params, budget, deadline)
        if not reached:
            reached_all = False
            continue
        rows = [response] if path == "/api/get" and response else (response or [])
        for record in rank_candidates(rows, duration):
            if record.get("id") not in collected:
                collected[record.get("id")] = (record, tier)

    return list(collected.values())[:MAX_CANDIDATES], reached_all


def _empty(title="", artist="", album="", duration=0.0):
    return {
        "v": CACHE_VERSION,
        "at": time.time(),
        "asked": {"title": title, "artist": artist, "album": album,
                  "duration": round(duration or 0, 1)},
        # True when a query went unanswered, so "no candidates" here means "could
        # not look", not "nothing exists". Only ever False in a cached file, since
        # an unreachable search is not cached at all.
        "unreachable": False,
        "candidates": [],
    }


def fetch(title, artist, album, duration, should_stop=lambda: False):
    """Look up lyrics for one track.

    Returns {'tier', 'how', 'loose', 'candidates': [...]}, where each candidate is a
    dict with 'id', 'artist', 'track', 'album', 'duration', 'duration_delta',
    'instrumental', 'synced' and 'plain'. Ranked best-first; the caller decides which
    one to show and lets the user step to the next.

    'unreachable' is True when LRCLIB could not be asked. Such a result is returned
    but not cached, so the next track change retries instead of repeating a verdict
    that was never reached.
    """
    if not title:
        return _empty()

    key = (title, artist, round(duration or 0))
    cache_file = _cache_path(key)
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            # A hit with no candidates only means LRCLIB had nothing *at the time*.
            # Contributors add tracks constantly, so those expire; real hits keep.
            fresh = cached.get("candidates") or (
                time.time() - (cached.get("at") or 0) < NEGATIVE_TTL
            )
            if cached.get("v") == CACHE_VERSION and fresh:
                for candidate in cached["candidates"]:
                    candidate["synced"] = [tuple(x) for x in candidate.get("synced", [])]
                return cached
        except (OSError, ValueError):
            pass

    found, reached_all = _find(title, artist, album, duration, should_stop)
    if should_stop():
        return _empty(title, artist, album, duration)

    # What Spotify said is kept alongside, so a stored match can be audited later —
    # the old cache recorded only LRCLIB's side, which made every past mismatch
    # impossible to re-check without replaying the search.
    result = _empty(title, artist, album, duration)
    for record, tier in found:
        synced = parse_lrc(record["syncedLyrics"]) if record.get("syncedLyrics") else []
        plain = record.get("plainLyrics") or None
        matched_duration = record.get("duration") or 0
        result["candidates"].append({
            # LRCLIB's own row id, so a user's choice sticks to this exact record
            # rather than to "whatever this track matches next time".
            "id": record.get("id"),
            # Per candidate, because the ladder no longer stops at one tier.
            "tier": tier,
            "how": TIERS.get(tier, "?"),
            "loose": tier >= LOOSE_TIER,
            "artist": record.get("artistName") or "",
            "track": record.get("trackName") or "",
            "album": record.get("albumName") or "",
            "duration": matched_duration,
            # Length gap against what Spotify reports: the clearest hint that the
            # LRC was timed against a different release.
            "duration_delta": round(matched_duration - (duration or 0), 1),
            "instrumental": bool(record.get("instrumental") and not (synced or plain)),
            "synced": synced,
            "plain": plain,
        })

    # A blank is only cached when the whole ladder actually ran. A single 503 used
    # to be written as "no lyrics" and then honoured for NEGATIVE_TTL — one unlucky
    # second cost a week of 找不到歌詞 on a track LRCLIB holds six records for.
    # A partial search that did find something is still cached: it is usable, and
    # 重新搜尋 in the menu drops the file when the user wants the rest.
    if reached_all or result["candidates"]:
        try:
            cache_file.write_text(
                json.dumps(result, ensure_ascii=False), encoding="utf-8"
            )
            _prune_cache()
        except OSError:
            pass
    # Set after the write, so the flag never reaches disk and a cached result is
    # never replayed as "the server was busy".
    result["unreachable"] = not reached_all
    return result


def forget(key):
    """Drop one track's cached verdict so the next lookup searches again."""
    try:
        _cache_path(key).unlink(missing_ok=True)
    except OSError:
        pass


def line_index_at(synced, position):
    """Index of the lyric line active at `position` seconds, or -1 before the first."""
    low, high, found = 0, len(synced) - 1, -1
    while low <= high:
        mid = (low + high) // 2
        if synced[mid][0] <= position:
            found, low = mid, mid + 1
        else:
            high = mid - 1
    return found
