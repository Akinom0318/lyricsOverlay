# lyricsOverlay

A small always-on-top lyrics widget for Windows that follows whatever Spotify is
playing. Spotify can stay minimised; the widget shows nothing but the lyrics.

繁體中文說明請見 **[README.zh-TW.md](README.zh-TW.md)**.

> **The interface is in Traditional Chinese.** The menu, the status messages and the
> hints are all 繁體中文. The lyrics themselves are whatever LRCLIB holds for the
> track. If that is a problem for you, the UI strings are all in `theme.py`,
> `overlay.py` and `lyrics.py` and are easy to replace.

- **No Spotify account linking.** No OAuth, no client ID, no developer app. Works
  with a free account.
- **No API key for lyrics either.** Lyrics come from [LRCLIB](https://lrclib.net),
  which is free and open.
- **Nothing on screen but lyrics.** One small square in the corner is the only
  control; everything else is transparent.

## Install

### The .exe

Download `lyricsOverlay.exe` from the
[latest release](../../releases/latest) and run it. There is nothing to install and
no Python needed.

Two things worth knowing up front:

- **Windows SmartScreen will warn you.** The binary is unsigned, because a code
  signing certificate costs money. Click *More info* → *Run anyway*, or build it
  yourself from source — the build is reproducible from this repository and runs in
  public CI, so you can compare.
- **The first launch takes a few seconds.** It is a one-file bundle that unpacks
  itself to a temporary directory on each start.

Settings and the lyrics cache go in `%LOCALAPPDATA%\lyricsOverlay`. Deleting that
folder resets the app completely.

### From source

Windows, with Python 3.13 — that is what this is developed and tested against.
Older 3.x releases are likely fine but have not been tried.

```bash
git clone https://github.com/Akinom0318/lyricsOverlay.git
cd lyricsOverlay
pip install -r requirements.txt
python main.py
```

Or double-click `run.bat`, which starts it without a console window. Run from
source, settings and cache stay in the project directory instead.

## Use

Everything is driven from the **small solid square in the top-left corner** — the
only visible control.

| Action | Result |
| --- | --- |
| Left-drag the square | Move the whole box |
| Drag the square's **own top-left corner** (cursor turns diagonal) | Resize |
| Right-click anywhere | Open the menu |
| Left / Right arrow | Nudge the timing by ±100 ms |

A dashed outline marks the box's edges while you move or resize it, and lingers
briefly after you let go. The box is otherwise fully transparent, so that outline is
the only way to see where its edges are.

The menu holds font size, the timing correction, a black/white ink toggle, the lyric
source switcher, and a lock that freezes the position.

### If the lyrics are out of sync

Use **歌詞校正** in the menu. The slider shifts the lyric timeline, and the caption
shows exactly what it is doing — `歌詞時間軸 -5.00s　本句 00:10.0 → 00:05.0`.
Negative means the lyrics arrive earlier.

The correction is remembered **per track**, so a file that was timed against a
different release of the song stays fixed once you have fixed it. There is also a
global default for the constant part, such as Bluetooth audio latency.

### If the lyrics are the wrong song

LRCLIB is community-contributed and several records may match one title. The widget
collects **every** search hit as a candidate and the menu steps through them, naming
the next one and whether it has a timeline:

```
這首不對，換下一個（3/6：Masayoshi Soken，有時間軸）
```

Your choice is remembered for that track. Stepping past the last candidate sets it
to "show nothing", which is also remembered.

This is deliberate rather than lazy: whether a record is really this song often
cannot be decided from metadata. For one track in testing, the *correct* record sat
1.3 s from the Spotify duration while a *wrong* one for a different track sat 1.4 s
away — so no threshold separates them, and guessing silently is worse than asking.

## Limitations

- **Windows only.** Now-playing state comes from the Windows SMTC API, the one
  behind the media flyout. There is no macOS or Linux equivalent here.
- **Spotify only**, in practice. SMTC is generic, but `source.py` filters to
  Spotify; it is about three lines to change.
- **Lyrics depend entirely on LRCLIB.** A track nobody has contributed has no
  lyrics, and some records have the words but no timeline (shown as
  `缺乏時間軸的歌詞`).
- **LRCLIB sheds load.** It computes queries it has not seen before and answers
  `503` when it cannot keep up. The widget retries in the background at 8 s, 20 s
  and 45 s, and says so instead of claiming the song has no lyrics.
- **No audio-reactive visuals are possible.** Spotify's playback is DRM-protected
  and SMTC carries metadata only, so nothing here can see the waveform.

## Credits

Lyrics data from **[LRCLIB](https://lrclib.net)** — free, open, no API key, and run
on donated resources. If you use this widget regularly, consider
[contributing lyrics](https://lrclib.net) or supporting them. Please do not point a
modified build at LRCLIB with aggressive retry settings.

Built with [PySide6](https://doc.qt.io/qtforpython-6/) (Qt for Python) and
[winrt](https://pypi.org/project/winrt-runtime/).

Not affiliated with Spotify. "Spotify" is a trademark of Spotify AB.

## Contributing

Issues and pull requests are welcome. The code is deliberately heavy on comments
explaining *why* a thing is the way it is, usually because the obvious version was
tried first and produced a concrete bad result — see
**[docs/design-notes.md](docs/design-notes.md)** before changing the matching, the
retry policy or the layout, since most of the plausible-looking simplifications are
things that were already measured and rejected.

The three layers — now-playing source, lyrics provider, widget — are independent, so
supporting another player or another lyrics service means writing one module rather
than touching the overlay.

## License

[MIT](LICENSE).
