# Design notes

Why lyricsOverlay works the way it does, and what was measured to decide it. For
installing and using it, see the [README](../README.md).

Most of this is the record of a wrong answer being corrected. The matching ladder,
the candidate list, the retry policy and the fixed-size layout all started out as
something simpler that produced a concrete bad result; the measurements that forced
each change are kept here because the simpler version is the one anyone would
reasonably try first.

## Why it does not need the Spotify API

Playback state comes from **SMTC** (`GlobalSystemMediaTransportControlsSessionManager`),
the same source that powers the Windows media flyout. No OAuth, no client ID, works
with a free account, and reports position accurately enough to sync lyrics.

Lyrics come from **LRCLIB** — free, no API key, returns LRC-format synced lyrics.

## Use

Everything is driven from the small solid square in the top-left corner — the only
visible control. The rest of the box is transparent and holds nothing but lyrics.

| Action | Result |
| --- | --- |
| Left-drag the square | move the whole box |
| Drag the square's **own top-left corner** (8 px, cursor turns diagonal) | resize width and height |
| Right-click the square (or the lyrics) | open the menu |
| Left / Right arrow | nudge the timing offset by 100 ms |

A dashed outline in the active ink marks the box's edges throughout **both** a move
and a resize — the box is otherwise fully transparent, so it is the only cue to where
its edges are while you place it — and lingers for `OUTLINE_LINGER_MS` after you let
go.

Resizing pins the bottom-right edge, so the box grows up and to the left. The box
never resizes itself to fit the text — the size you set is the size it stays.

### Fitting three lines into a fixed box

The current line is the one that matters, so it gets priority twice over:

- The previous and next lines are **pinned to exactly one row** and elided with `…`
  when too long. Sharing the height by fixed proportions meant a two-row current
  lyric was clipped by neighbours that did not need their share.
- The current line then takes **every pixel the neighbours leave**, and if its
  wrapped text still overflows, its font shrinks until it fits — down to
  `MIN_FIT_RATIO` (55%) of the chosen size. The size from the slider is a maximum,
  not a fixed value; short lines render at the full size again.

`EDGE_PADDING` and `LINE_GAP` in [`overlay.py`](overlay.py) set the padding around
and between the lines.

Menu: match summary, font-size slider, timing-offset slider (plus reset and
promote-to-global), black/white ink toggle, lock position, close. Everything persists
in `settings.json`.

### Ink

The handle square is drawn in the active ink with a 1 px edge in the *opposite* ink on
all four sides. Whichever way the ink is flipped, one of the two contrasts with
whatever is behind it, so the square can never disappear into a same-coloured
wallpaper and leave the widget with no reachable control.

`white` (default) is for dark wallpapers: white text, white square, white outline,
with a dark drop shadow behind the text and a dark menu so the small UI stays
readable. `black` inverts all of it — black text, black square and outline, white
shadow, light menu. Defined in one place, [`theme.py`](theme.py).

### How a track is matched

Spotify's own lyrics are never read — only its metadata (title, artist, album,
duration). Matching against LRCLIB runs strict to loose and stops at the first hit:

| Tier | Query | Meaning |
| --- | --- | --- |
| 1 | title + artist + album + duration (`/api/get`) | exact release |
| 2 | title + artist (`/api/search`) | right song, release unconfirmed |
| 3 | title only | loose |
| 4 | title with suffixes stripped | loose |

Tiers 3 and 4 exist because SMTC reports a localised artist name — for an FFXIV track
both `artist` and `album_artist` come back as `祖堅 正慶` where LRCLIB stores
`Masayoshi Soken` (verified against a live session) — and because Spotify appends
suffixes LRCLIB does not store (`- P3R ver.`, `- Remastered 2021`).

Duration is the one signal that survives translation, since titles and artists vary by
language, casing and separators but seconds do not. `_best_match` prefers candidates
within `SAME_RELEASE`, accepts up to `SAME_SONG`, and **rejects anything beyond that**
rather than falling back to the best of a bad pool — without the hard gate, a loose
search for "Blinding Lights" returns U2's "City of Blinding Lights", 53 s longer.

#### Every hit is kept

All the searches run; none of them ends the ladder early. A hit that carries no
timeline is still worth offering, and stopping at the first one left tracks whose
closest match is plain-text or instrumental with no synced alternative to switch to,
even when LRCLIB held one further down. Candidates stay in **search order** — strictest
query first, and within one query synced before plain before instrumental, closest
length first — capped at `MAX_CANDIDATES`.

The **default selection** is the first candidate that both has a timeline and sits
within `SAME_RELEASE` of the Spotify duration; failing that, the first candidate. The
length guard is what keeps a genuinely instrumental track honest: "Silver Tears" offers
ten candidates of which the only synced one is a different band's song 7.5 s adrift, so
the default stays on the correct instrumental and reports `此曲為純音樂`. Meanwhile
"Sunrise" leads with an exact-match row that is mis-tagged instrumental, and the default
steps past it to the synced row from the same album.

Selecting is still the user's: the menu names the next source and whether it has a
timeline (`換下一個（3/6：Masayoshi Soken，有時間軸）`), and the summary line counts how
many of the candidates can scroll.

Cost of searching every tier: a cold lookup measured 4.2–5.3 s against LRCLIB (four to
six requests, some of them refused — see below), versus 7–9 ms once cached. It runs on
a worker thread, so the widget stays responsive and shows `搜尋歌詞…` meanwhile.

#### A busy server is not an answer

LRCLIB sheds load with `503 ServerOverloaded` (`retry-after: 1`) on queries it has not
already computed — broad ones most of all, so the title-only tier is the first to go.
Earlier this was indistinguishable from "no such song": `_request` returned `None` for
every non-200, the blank result was written to the cache, and `NEGATIVE_TTL` then
honoured it for a week. That is how "WHITE ALBUM" (冬馬かずさ) came to report 找不到歌詞
while LRCLIB held six records for it, five of them synced.

`_request` now returns `(reached, data)`. A 404 is an answer; a 503, a timeout or a
dropped connection is not. A blank is cached only when the whole ladder actually ran;
a partial search that found something is still cached, because it is usable. The flag
never reaches disk, so a cached result is never replayed as "the server was busy".

##### Where the retry belongs

Not inside the request. Measured over a cold ladder of 16 distinct searches, retrying
every 1.2 s:

| attempts | answered |
|---|---|
| 1 | 4/16 |
| 2 | 6/16 |
| 3 | 10/16 |
| 5 | 11/16 |

Each extra attempt costs about 2.5 s — a 503 takes 1.3 s to come back, plus the pause.
Three attempts per tier made a cold lookup take **14–15 s** on every track, because the
tiers that shed load are the ones that burn the full allowance. Retrying in place buys
little and charges the user for all of it.

So the ladder makes one pass (`SEARCH_DEADLINE` caps it at 8 s; measured **4.2–5.3 s**
cold, 7–9 ms cached) and the **widget** repeats the whole lookup at
`RETRY_BACKOFF_MS` = 8 s, 20 s, 45 s. Nobody waits on those, they spread the load that
LRCLIB is short of, and results **merge** rather than replace, so a retry can only add
sources — anything already on screen keeps its place and the line being read does not
jump. Retrying stops as soon as a candidate with a timeline arrives, so a track that
is simply instrumental is not hammered.

Replayed against the live server, the two tracks whose first pass came back empty both
recovered: "The Ewer Brimmeth" on the 8 s retry (6 candidates, 4 synced), "Give it All"
on the 20 s one.

The status line names the wait — `歌詞伺服器忙線，8 秒後自動重試` — and after the last
round says `歌詞伺服器忙線，右鍵可手動重試`. An earlier version said 稍後會再試 and then
never retried, which is worse than saying nothing. Only timeouts are retried in place
(once, from `RETRY_BUDGET`), because those are a local blip rather than the server
declining.

#### Choosing between candidates

Length is not evidence of *identity*, and no heuristic settles it. A title-only search
for "Desert Sun" returns nine artists, and the closest by length was a rock song, not
the soundtrack cue playing. Meanwhile the *correct* record for "Give it All" is filed
under the band `THE PRIMALS` on their own album — no artist or album overlap with the
game soundtrack Spotify reports — and its 1.3 s gap is *smaller* than the 1.4 s of that
wrong "Desert Sun" match. Any rule separating the two would be overfitting.

An earlier version tried to gate loose matches on artist- and album-name agreement.
It rejected wrong matches, and also rejected correct ones like "Give it All", because
the signals it needed genuinely are not there.

So the matcher does not judge. `fetch` returns **every plausible record**, ranked
best-first, and the widget shows the first one and lets the user step through the rest:

- The banner names the source on screen: `※ 歌詞來源（1/3）：THE PRIMALS，長度差 -1.3s`.
- The menu offers **這首不對，換下一個來源（2/3）**, then **設為不顯示歌詞** at the
  end, then wraps back round — so no state is a dead end.
- **重設歌詞來源選擇** forgets the choice entirely.

The pick is stored in `match_choices` as an LRCLIB row id rather than a position, so a
changed candidate list cannot silently point the choice at a different song; an id that
no longer appears falls back to the first candidate. `MAX_CANDIDATES` caps the list.

Every path that changes the selection ends in `_apply_choice`, which re-renders
immediately. An earlier version stored the verdict without re-rendering, so undoing a
block left the box blank until the track changed — it looked like the block could not
be undone.

#### Instrumentals

LRCLIB flags instrumental rows (`instrumental: true`, null lyrics). They are ranked
after synced and plain records rather than discarded, and selecting one reports
`此曲為純音樂` instead of `找不到歌詞` — the lookup succeeded, the track simply has no
words. Before instrumental rows were ranked at all, FFXIV's instrumental "Silver Tears"
fell through to a vocal track by an unrelated band 7.5 s away.

Tier 3 and 4 matches show a banner on the upper line for a few seconds after the track
changes, unless the user has already chosen a source for that track. The right-click
menu always shows which tier matched, which of the candidates is on screen, the record
itself, and the length gap.

### Timing offset

Lyrics running ahead of the audio is normal and has two fixed-size causes: SMTC
reports the *decode* position, which leads the sound by the audio buffer and device
latency (~100–300 ms), and an LRC file may have been timed against a different
release of the track (different intro length — can be seconds).

A tier 1 match rules out the second cause but not the first, and never guarantees the
LRC itself was timed carefully — the files are hand-made, so some drift with the
transcriber. The banner flags *matching* confidence; it does not promise good timing.

Both causes are constant, so a constant correction fixes them. The offset **shifts the
lyric timeline**: a line stamped 00:10 with a −5 s offset becomes active at playback
00:05. The menu says so directly, using the current line — `歌詞時間軸 -5.00s　本句
00:10.0 → 00:05.0` — rather than the old "faster/slower" wording, which described a
rate and never showed where a line would land.

#### Making it tunable

The control was measurably hard to aim, and all three causes were fixed together:

| Problem | Measured | Fix |
| --- | --- | --- |
| Too coarse | ±5 s over a 208 px groove = **48.1 ms per pixel** | Default range ±1.5 s → **14.4 ms/px**; `校正範圍` in the menu widens it to ±5 s, and a stored value beyond the narrow range widens it automatically |
| Drag never landed on round numbers | Qt applies `singleStep` to the keyboard and wheel only, so drags produced values like `1699` | Dragging snaps to `OFFSET_SNAP_MS` (25 ms). Snapping checks `isSliderDown()`, so it applies to drags only — otherwise it would swallow the ±10 ms buttons |
| No feedback while adjusting | The menu is 706x317 against a 489x169 box — wider and nearly twice as tall, so it covered the lyrics entirely | `_menu_position` places the menu below, above, or beside the box, clamped to the screen |

The menu also carries `−100 / −10 / 歸零 / +10 / +100` buttons — real widgets, so a
click adjusts without dismissing the menu — and states the existing keyboard shortcut,
which was previously undiscoverable. The value is stored **per track** under `track_offsets`, so tuning one
song does not disturb the others; `此校正值套用為全域預設` promotes the current value
to `offset_ms`, used by any track without its own entry.

It is *not* clock drift: SMTC's `position` field is frozen between ~4.5 s updates,
and `source.py` re-advances it from the timestamp SMTC attaches. Measured error over
12 s of playback was 0.04 s, so the error does not grow with time.

## Layout

| File | Role |
| --- | --- |
| `source.py` | Now-playing provider (SMTC). Swap this to support another player. |
| `lyrics.py` | Lyrics provider (LRCLIB), LRC parser, disk cache in `.cache/`. |
| `overlay.py` | The box, the handle, polling threads, and rendering. |
| `theme.py` | The two ink schemes — every colour in the app comes from here. |
| `config.py` | Settings persistence. |
| `paths.py` | Where settings and cache live; see below. |

### Where the app writes

Run from source, settings and cache sit next to the code, which keeps a checkout
self-contained. A packaged build cannot: PyInstaller's one-file mode unpacks into a
temporary directory and deletes it on exit, so `Path(__file__)` there points at
something that will not exist next launch — settings and the lyrics cache would be
lost every run. Writing beside the .exe is no better, since it may sit somewhere
unwritable such as Program Files. So a frozen build uses
`%LOCALAPPDATA%\lyricsOverlay` instead. `paths.data_dir()` is the single place that
decides, and `LYRICS_OVERLAY_CONFIG` still overrides the settings path for tests.

The three layers are deliberately independent, so adding an Apple Music source or a
Musixmatch lyrics provider means writing one new module, not touching the widget.

## Notes and known limits

- SMTC only refreshes `position` on state changes, so `source.py` advances it using
  the timestamp SMTC attaches, and `overlay.py` interpolates with a local clock
  between polls. Seeking snaps back into sync within one poll (~0.7s).
- Spotify sometimes reports a localised artist name (e.g. `小宮知子` where LRCLIB
  stores `Haruko Komiya`), and appends suffixes like `- P3R ver.`. `lyrics.fetch`
  falls back to progressively looser searches to cope.
- Tracks with no entry in LRCLIB show `找不到歌詞`; tracks with only unsynced
  lyrics show a note rather than scrolling.

## Checks

**These files are not in the repository.** They are gitignored by the author's
preference, so a clone will not have them; the list is here as a record of what is
covered and of the shape the suites take, not as something you can run after cloning.
Each script is standalone — no pytest, no fixtures — and prints `N/N passed`.

- `python test_review_fixes.py` — network-free regression suite, one case per bug
  fixed from the code review (47 assertions).
- `python test_matching.py` — every mismatch this project has actually produced, plus
  the correct title-only matches that must survive. Hits the network, so it also fails
  when LRCLIB is shedding load: its title-only cases need the broad queries that are
  exactly the ones answered with 503. Check `/api/search?track_name=…` by hand before
  reading a failure here as a regression.
- `python test_outage.py` — a 503 is never cached as 找不到歌詞, never retried in
  place, and told apart from a 404 (network-free).
- `python test_retry_ui.py` — the busy message is true: a retry really is queued, the
  backoff grows, results merge instead of replacing, and a retry for a track that has
  moved on is dropped (network-free).
- `python test_candidates.py` — every hit is kept in search order, and the default
  selection lands on a usable timeline without preferring one at any cost.
- `python test_decisions.py` — stepping through lyric sources and undoing the choice.
- `python test_offset_ui.py` — timing-correction resolution, snapping, nudge buttons,
  caption wording, and that the menu stays clear of the lyrics.
- `python test_idle_states.py` — the three idle situations read differently.
- `python test_layout.py` — the current line is never clipped, at four font/box sizes.
- `python test_ui.py` — match banner, menu summary, handle move/resize, ink flip.
- `python test_pipeline.py` — live matching against LRCLIB.
- `python smoke.py` — reads real Spotify state and prints the current lyric line.

Any test that constructs an `Overlay` must `import testenv` **first**. `Overlay` loads
settings on construction and saves them on close, drag and resize, so without the
redirect a test run rewrites the real `settings.json` — font size, geometry and the
hand-tuned per-track offsets included. `testenv` points `LYRICS_OVERLAY_CONFIG` at a
temporary file.

## Cache

`.cache/` holds one JSON per looked-up track, keyed by artist+title+duration with a
digest appended so long titles and punctuation variants cannot collide. Each entry
also records what Spotify reported under `asked`, so a stored match can be re-checked
later; earlier versions kept only LRCLIB's side, which made every past mismatch
impossible to audit without replaying the search. Entries with
lyrics are kept indefinitely; "no lyrics found" expires after `NEGATIVE_TTL` (a week),
because LRCLIB is community-filled and a track absent today may exist next month. A
blank is only written when the whole search actually ran — see **A busy server is not
an answer**. The
directory is capped at `CACHE_LIMIT` entries, oldest evicted, and is wiped whenever
`CACHE_VERSION` changes — the naming scheme has changed across versions, so stale
entries would otherwise be unreachable rather than merely old.
