"""The on-screen widget: a resizable lyrics box with one small control handle."""
import time

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

import config
import lyrics
import source
import theme

POLL_INTERVAL_MS = 700
TICK_INTERVAL_MS = 60
HINT_SECONDS = 6      # how long the loose-match banner stays up after a track change
OUTLINE_LINGER_MS = 700  # outline stays briefly after a resize ends
# LRCLIB sheds load on queries it has not already computed, and a lookup that lost
# a tier to that is worth repeating — but not immediately, since the thing in short
# supply is the server's capacity to compute. Spaced out, and only while the track
# still has no timeline to scroll.
RETRY_BACKOFF_MS = (8000, 20000, 45000)

EDGE_PADDING = 14     # breathing room at the top and bottom of the box
LINE_GAP = 10         # gap between the previous / current / next lines
MIN_FIT_RATIO = 0.55  # the current line shrinks to at most this much of the chosen size


SLIDER_WIDTH = 220
OFFSET_SNAP_MS = 25       # dragging lands on multiples of this
OFFSET_RANGES = (1500, 5000)  # narrow default, wide for a differently-timed release
MENU_GAP = 8              # clearance between the lyrics box and the menu

HANDLE_SIZE = 15
GRIP_SIZE = 8         # the handle's own top-left corner resizes instead of moving
MIN_WIDTH = 220
MIN_HEIGHT = 70


class PlayerWatcher(QThread):
    """Polls SMTC off the UI thread."""

    updated = Signal(object)  # source.NowPlaying | None

    def __init__(self):
        super().__init__()
        self._running = True

    def run(self):
        while self._running:
            self.updated.emit(source.poll())
            self.msleep(POLL_INTERVAL_MS)

    def stop(self):
        self._running = False
        self.wait(2000)


class LyricsFetcher(QObject):
    """Fetches lyrics for one track on a worker thread."""

    ready = Signal(object, object)  # track key, result dict

    def __init__(self):
        super().__init__()
        self._stopping = False
        # Written by the UI thread, read by the worker. A lone reference assignment,
        # so no lock is needed; the worst case is one stale lookup running anyway.
        self.wanted = None

    def stop(self):
        self._stopping = True

    def fetch(self, now):
        # Requests queue up on one thread with no cancellation, so skipping the ones
        # already superseded keeps a burst of track skips from serialising.
        if self._stopping or (self.wanted is not None and now.key != self.wanted):
            return
        result = lyrics.fetch(
            now.title,
            now.artist,
            now.album,
            now.duration,
            should_stop=lambda: self._stopping,
        )
        if not self._stopping:
            self.ready.emit(now.key, result)


class Handle(QWidget):
    """The solid square in the top-left corner — the widget's only control surface.

    Its own top-left corner resizes the box; the rest of it drags the box. Right-click
    anywhere on it opens the menu.
    """

    def __init__(self, overlay):
        super().__init__(overlay)
        self.overlay = overlay
        self.setFixedSize(HANDLE_SIZE, HANDLE_SIZE)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda point: self.overlay.show_menu(self.mapToGlobal(point))
        )
        self._mode = None  # "move" | "resize"

    def _in_grip(self, point):
        return point.x() < GRIP_SIZE and point.y() < GRIP_SIZE

    def paintEvent(self, event):
        painter = QPainter(self)
        colors = self.overlay.palette_colors
        painter.fillRect(self.rect(), colors["handle"])
        # A 1 px edge in the opposite ink on all four sides: whichever ink is
        # active, one of the two contrasts with the wallpaper behind it, so the
        # square stays findable after a flip.
        painter.setPen(QPen(colors["handle_edge"], 1))
        painter.drawRect(QRect(0, 0, self.width() - 1, self.height() - 1))

    def mouseMoveEvent(self, event):
        if self._mode == "resize":
            self.overlay.resize_to(event.globalPosition().toPoint())
            return
        if self._mode == "move":
            self.overlay.move_to(event.globalPosition().toPoint())
            return
        self._update_cursor(event.position().toPoint())

    def _update_cursor(self, position):
        if self.overlay.settings["locked"]:
            self.setCursor(Qt.ForbiddenCursor)
        elif self._in_grip(position):
            self.setCursor(Qt.SizeFDiagCursor)
        else:
            self.setCursor(Qt.OpenHandCursor)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        # Resizing drags the top-left corner, which moves the window origin, so
        # "lock position" has to block it too — otherwise the box still travels.
        if self.overlay.settings["locked"]:
            return
        anchor = event.globalPosition().toPoint()
        if self._in_grip(event.position().toPoint()):
            self._mode = "resize"
            self.overlay.begin_resize(anchor)
        else:
            self._mode = "move"
            self.overlay.begin_move(anchor)
            self.setCursor(Qt.ClosedHandCursor)

    def mouseReleaseEvent(self, event):
        if self._mode:
            self.overlay.end_drag()
            self._mode = None
        self._update_cursor(event.position().toPoint())


class Overlay(QWidget):
    request_fetch = Signal(object)

    def __init__(self):
        super().__init__()
        self.settings = config.load()
        self.palette_colors = theme.get(self.settings["ink"])

        self.track_key = None
        self.track_label = None
        self.lyric_lines = []
        self.candidates = []
        self.lookup_unreachable = False
        self.last_now = None
        self._retry_round = 0
        self._retry_in = None  # seconds until the next automatic retry, if any
        self.match = None
        self.hint_until = 0.0
        self.status_text = "等待 Spotify…"
        self.anchor_position = 0.0
        self.anchor_clock = time.monotonic()
        self.playing = False
        self.duration = 0.0

        self._drag_anchor = None
        self._start_geometry = None
        self._outline_visible = False
        self._shown = None  # last (previous, current, next) actually rendered

        self._build_ui()
        self._start_workers()

    # ---------- UI ----------

    def _build_ui(self):
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool  # keeps it out of the taskbar and Alt-Tab
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)  # so arrow-key nudging works
        # Right-clicking the lyrics works too, as a convenience over the handle.
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda point: self.show_menu(self.mapToGlobal(point))
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            HANDLE_SIZE + 12, EDGE_PADDING, HANDLE_SIZE + 12, EDGE_PADDING
        )
        layout.setSpacing(LINE_GAP)

        self.labels = []
        self.shadows = []
        for role in ("side", "main", "side"):
            label = QLabel("", alignment=Qt.AlignCenter)
            # Only the current line wraps, and it takes every pixel the two
            # neighbours do not need — otherwise a two-line current lyric gets
            # clipped by its own fixed share of the box.
            label.setWordWrap(role == "main")
            label.setSizePolicy(
                QSizePolicy.Ignored,
                QSizePolicy.Ignored if role == "main" else QSizePolicy.Fixed,
            )
            label.setProperty("role", role)
            # Built once: a QGraphicsDropShadowEffect forces the label through an
            # offscreen pixmap on every repaint, and replacing it per slider step
            # was 3 new effects per step. Held in self.shadows because
            # graphicsEffect() comes back None without a Python-side reference.
            shadow = QGraphicsDropShadowEffect(blurRadius=14, xOffset=0, yOffset=1)
            label.setGraphicsEffect(shadow)
            self.shadows.append(shadow)
            layout.addWidget(label, 1 if role == "main" else 0)
            self.labels.append(label)

        self.handle = Handle(self)
        self.handle.move(0, 0)

        self.outline_timer = QTimer(self, singleShot=True)
        self.outline_timer.timeout.connect(self._hide_outline)

        self.resize(self.settings["window_w"], self.settings["window_h"])
        if self.settings["window_x"] is not None:
            self.move(self.settings["window_x"], self.settings["window_y"])
        else:
            screen = QApplication.primaryScreen().availableGeometry()
            self.move(
                screen.center().x() - self.width() // 2,
                screen.bottom() - self.height() - 60,
            )
        self._apply_theme()

    def _apply_fonts(self):
        """Font sizes only — the path the size slider drives, so it stays cheap."""
        size = self.settings["font_size"]
        for label, role in zip(self.labels, ("side", "main", "side")):
            font = QFont()
            font.setPointSize(size if role == "main" else max(9, int(size * 0.62)))
            font.setBold(role == "main")
            label.setFont(font)
            if role == "side":
                # One row exactly, so the current line's share is whatever is left.
                label.setFixedHeight(QFontMetrics(font).height())
        self._shown = None  # elision and auto-fit depend on the font

    def _apply_theme(self):
        """Colours and fonts. Only an ink change needs the colour half.

        setStyleSheet unpolishes and repolishes the whole subtree and reparses the
        CSS, so it is kept out of the slider's path — colours cannot change there.
        """
        self.palette_colors = theme.get(self.settings["ink"])
        for label, shadow, role in zip(
            self.labels, self.shadows, ("side", "main", "side")
        ):
            colour = (
                self.palette_colors["text"]
                if role == "main"
                else self.palette_colors["text_dim"]
            )
            label.setStyleSheet(f"color: {colour}; background: transparent;")
            # A shadow in the opposite ink keeps the text legible on a busy
            # wallpaper of either brightness.
            shadow.setColor(self.palette_colors["shadow"])
        self._apply_fonts()
        self.handle.update()
        self.update()

    def paintEvent(self, event):
        """Draws the sizing outline. The box is otherwise fully transparent."""
        if not self._outline_visible:
            return
        painter = QPainter(self)
        pen = QPen(self.palette_colors["outline"], 1, Qt.DashLine)
        painter.setPen(pen)
        painter.drawRect(QRect(0, 0, self.width() - 1, self.height() - 1))

    # ---------- workers ----------

    def _start_workers(self):
        self.watcher = PlayerWatcher()
        self.watcher.updated.connect(self._on_player_update)
        self.watcher.start()

        self.fetch_thread = QThread()
        self.fetcher = LyricsFetcher()
        self.fetcher.moveToThread(self.fetch_thread)
        self.request_fetch.connect(self.fetcher.fetch)
        self.fetcher.ready.connect(self._on_lyrics_ready)
        self.fetch_thread.start()

        self.tick = QTimer(self, interval=TICK_INTERVAL_MS)
        self.tick.timeout.connect(self._render)
        self.tick.start()

    def _on_player_update(self, now):
        # Empty metadata is not a track: SMTC reports ("", "", 0) while Spotify is
        # starting, during ads, and before a new session's properties land. Treated
        # as a track it produced a real lookup for the empty string and left
        # track_label as "" — a bogus key into track_offsets.
        if now is None or not (now.title or now.artist):
            self.track_key = None
            self.track_label = None
            self.lyric_lines = []
            self.candidates = []
            self.lookup_unreachable = False
            self._retry_round = 0
            self._retry_in = None
            self.match = None
            self.hint_until = 0.0
            self.playing = False
            self.status_text = self._idle_text()
            return

        self.playing = now.playing
        self.duration = now.duration
        self.anchor_position = now.position
        self.anchor_clock = time.monotonic()

        # Kept so 重新搜尋 can reissue the same lookup; track_key alone has no album.
        self.last_now = now

        if now.key != self.track_key:
            self.track_key = now.key
            self.track_label = f"{now.artist} - {now.title}".strip(" -")
            self.lyric_lines = []
            self.candidates = []
            self.lookup_unreachable = False
            self._retry_round = 0
            self._retry_in = None
            self.match = None
            self.status_text = "搜尋歌詞…"
            self.fetcher.wanted = now.key
            self.request_fetch.emit(now)

    # ---------- which candidate to show ----------

    def _default_index(self):
        """First candidate that can actually scroll, else the first of all.

        The list itself stays in search order, but a plain-text or instrumental hit
        cannot be followed along with the music. Landing on the first synced one
        saves a manual step on the many tracks whose closest match has no timeline,
        without reordering what the user cycles through.

        The length guard matters: "Silver Tears" is genuinely instrumental, and its
        only synced candidate is a different band's song 7.5 s adrift. Preferring a
        timeline at any cost would default to that.
        """
        if not self.candidates:
            return None
        for index, candidate in enumerate(self.candidates):
            if (
                candidate["synced"]
                and abs(candidate["duration_delta"]) <= lyrics.SAME_RELEASE
            ):
                return index
        return 0

    def _chosen_index(self):
        """Index into self.candidates, or None for "none of these".

        The stored choice is an LRCLIB row id rather than a position, so a changed
        candidate list cannot silently point the choice at a different song.
        """
        if self.track_label not in self.settings["match_choices"]:
            return self._default_index()
        chosen_id = self.settings["match_choices"][self.track_label].get("id")
        if chosen_id is None:
            return None
        for index, candidate in enumerate(self.candidates):
            if candidate["id"] == chosen_id:
                return index
        return self._default_index()  # stored record is gone; start over

    def _store_choice(self, index):
        """Remember the pick. index None means none of the candidates fit."""
        if not self.track_label:
            return
        candidate = (
            self.candidates[index]
            if index is not None and 0 <= index < len(self.candidates)
            else None
        )
        self.settings["match_choices"][self.track_label] = {
            "id": candidate["id"] if candidate else None
        }
        config.save(self.settings)
        self._apply_choice()

    def next_candidate(self):
        """Step to the next source, ending at "none" before wrapping around.

        Whether a candidate is actually this song cannot be decided from metadata:
        the correct record for "Give it All" is filed under the band THE PRIMALS on
        its own album and sits 1.3 s from the Spotify duration, while a wrong match
        for "Desert Sun" sat 1.4 s away. So the user steps through them.
        """
        if not self.candidates:
            return
        current = self._chosen_index()
        if current is None:
            self._store_choice(0)
        elif current + 1 < len(self.candidates):
            self._store_choice(current + 1)
        else:
            self._store_choice(None)

    def refetch(self, keep=False):
        """Search LRCLIB again for the current track, ignoring the cached verdict.

        Needed because a lookup can come back incomplete: LRCLIB sheds load with a
        transient 503, and a tier that never answered may have been the one holding
        the synced record.

        `keep` leaves what is already on screen in place, so an automatic retry does
        not blank out lyrics the user is reading in order to look for better ones.
        """
        now = self.last_now
        if now is None:
            return
        lyrics.forget(now.key)
        if not keep:
            self.lyric_lines = []
            self.candidates = []
            self.match = None
            self._retry_round = 0
        self.lookup_unreachable = False
        self._retry_in = None
        if not self.candidates:
            self.status_text = "搜尋歌詞…"
        self.fetcher.wanted = now.key
        self.request_fetch.emit(now)

    def _has_timeline(self):
        return any(candidate["synced"] for candidate in self.candidates)

    def _schedule_retry(self):
        """Queue the next automatic retry. Returns the wait in seconds, or None.

        Only while the lookup actually lost a tier *and* nothing scrollable came
        back — a track that already has a timeline has nothing to gain, and a
        complete search that found nothing has nothing to retry.
        """
        if not self.lookup_unreachable or self._has_timeline():
            self._retry_round = 0
            return None
        if self._retry_round >= len(RETRY_BACKOFF_MS):
            return None
        delay = RETRY_BACKOFF_MS[self._retry_round]
        self._retry_round += 1
        key = self.track_key
        QTimer.singleShot(delay, lambda: self._retry_lookup(key))
        return delay // 1000

    def _retry_lookup(self, key):
        # The timer cannot be cancelled, so the guard is here: the track may have
        # changed, or a manual 重新搜尋 may have already settled it.
        if key != self.track_key or not self.lookup_unreachable:
            return
        if self._has_timeline():
            return
        self.refetch(keep=True)

    def _merge_candidates(self, found):
        """Union with what is already shown, keeping the order already on offer.

        A retry re-runs the whole ladder, and a tier that answered last time may be
        the one shedding load this time, so overwriting would lose it. Appending
        also keeps the selection stable: anything already ranked ahead stays ahead,
        so a retry can only add sources, never reshuffle the one being read.
        """
        merged = list(self.candidates)
        seen = {candidate["id"] for candidate in merged}
        for candidate in found:
            if candidate["id"] not in seen:
                seen.add(candidate["id"])
                merged.append(candidate)
        return merged[:lyrics.MAX_CANDIDATES]

    def reset_choice(self):
        if self.track_label:
            self.settings["match_choices"].pop(self.track_label, None)
            config.save(self.settings)
        self._apply_choice()

    def _apply_choice(self):
        """Render whichever candidate is selected. Re-runnable at any time.

        Every path that changes the selection ends here — an earlier version updated
        the stored verdict without re-rendering, so clearing a block left the box
        blank until the track changed and looked like the block could not be undone.
        """
        self._shown = None
        index = self._chosen_index()
        self.match = self.candidates[index] if index is not None else None
        self.lyric_lines = self.match["synced"] if self.match else []

        if not self.candidates and self.lookup_unreachable:
            # Nothing was found because nothing could be asked. Saying 找不到歌詞
            # here is a lie the user cannot act on. The wait is named rather than
            # promised vaguely — an earlier version said 稍後會再試 and then never
            # retried, which is worse than saying nothing.
            self.status_text = (
                f"歌詞伺服器忙線，{self._retry_in} 秒後自動重試" if self._retry_in
                else "歌詞伺服器忙線，右鍵可手動重試"
            )
        elif not self.candidates:
            self.status_text = "找不到歌詞"
        elif index is None:
            self.status_text = "已設為不顯示（右鍵可換來源）"
        elif self.lyric_lines:
            self.status_text = ""
        elif self.match["plain"]:
            # The lyrics were fetched in full; they simply carry no timestamps, so
            # there is nothing to scroll against the playback clock.
            self.status_text = "缺乏時間軸的歌詞"
        elif self.match["instrumental"]:
            # LRCLIB says so explicitly; reporting "not found" would suggest the
            # lookup failed when it actually succeeded.
            self.status_text = "此曲為純音樂"
        else:
            self.status_text = "找不到歌詞"

    def _on_lyrics_ready(self, key, result):
        if key != self.track_key:
            return  # track changed while we were fetching
        self.candidates = self._merge_candidates(result.get("candidates") or [])
        self.lookup_unreachable = bool(result.get("unreachable"))
        # Scheduled before rendering, because the status line names the wait.
        self._retry_in = self._schedule_retry()
        self._apply_choice()

        # A loose match may be a different release, or a different song entirely,
        # so say which source is on screen and how to change it. Not shown once the
        # user has answered for this track.
        wants_banner = (
            self.lyric_lines
            and self.match
            and self.match["loose"]
            and self.track_label not in self.settings["match_choices"]
        )
        # Assigned either way: a fresh result must not inherit the previous
        # result's countdown, or the banner outlives the reason for showing it.
        self.hint_until = time.monotonic() + HINT_SECONDS if wants_banner else 0.0

    def _idle_text(self):
        """Say which situation this is: three of them used to read as "not playing".

        Spotify can be playing happily while Windows reports no media session at all
        — most often because playback was handed to another device over Spotify
        Connect, so the desktop app is only a remote and nothing plays locally, or
        because Spotify's session registration was lost and a restart re-publishes it.
        """
        status = source.last_status
        if status.startswith("error"):
            return "讀取 Windows 媒體狀態失敗（右鍵可看細節）"
        if not source.spotify_running():
            return "Spotify 未執行"
        return "Windows 未回報 Spotify 播放（可能播在其他裝置，或重開 Spotify）"

    def _hint_text(self):
        if not self.match or time.monotonic() > self.hint_until:
            return None
        gap = self.match["duration_delta"]
        gap_note = f"，長度差 {gap:+.1f}s" if abs(gap) >= 1 else ""
        total = len(self.candidates)
        position = f"{(self._chosen_index() or 0) + 1}/{total}" if total > 1 else ""
        source_note = f"（{position}）" if position else ""
        return (
            f"※ 歌詞來源{source_note}：{self.match['artist']}{gap_note}"
            " · 右鍵可換下一個"
        )

    def _timeline_summary(self):
        """How many of the candidates can actually scroll."""
        synced = sum(1 for candidate in self.candidates if candidate["synced"])
        return synced, len(self.candidates)

    # ---------- rendering ----------

    def _offset_ms(self):
        """Per-track offset if one was tuned, otherwise the global default."""
        return self.settings["track_offsets"].get(
            self.track_label, self.settings["offset_ms"]
        )

    def _set_offset_ms(self, value):
        if self.track_label:
            self.settings["track_offsets"][self.track_label] = value
        else:
            self.settings["offset_ms"] = value

    def _offset_limit(self):
        """Slider half-width. Widens automatically if the stored value needs it."""
        limit = self.settings["offset_range_ms"]
        if limit not in OFFSET_RANGES:
            limit = OFFSET_RANGES[0]
        while abs(self._offset_ms()) > limit and limit != OFFSET_RANGES[-1]:
            limit = OFFSET_RANGES[OFFSET_RANGES.index(limit) + 1]
        return limit

    def _toggle_offset_range(self):
        wide = self.settings["offset_range_ms"] >= OFFSET_RANGES[1]
        self.settings["offset_range_ms"] = OFFSET_RANGES[0 if wide else 1]
        config.save(self.settings)

    @staticmethod
    def _clock(seconds):
        seconds = max(0.0, seconds)
        return f"{int(seconds) // 60:02d}:{seconds % 60:04.1f}"

    def _offset_caption(self, value):
        """Say it as a shift of the lyric timeline, with the resulting timestamp.

        The maths has always been `line time + offset`, but the old caption called it
        "faster"/"slower", which describes a rate rather than a shift and left no way
        to see where a line would actually land.
        """
        shift = f"{value / 1000:+.2f}s".replace("+0.00s", "±0.00s")
        index = (
            lyrics.line_index_at(self.lyric_lines, self._current_position())
            if self.lyric_lines
            else -1
        )
        if 0 <= index < len(self.lyric_lines):
            original = self.lyric_lines[index][0]
            return (f"  歌詞時間軸 {shift}　本句 {self._clock(original)}"
                    f" → {self._clock(original + value / 1000)}  ")
        return f"  歌詞時間軸 {shift}　例：00:10.0 → {self._clock(10 + value / 1000)}  "

    def _clear_track_offset(self):
        """Drop this track's override so it follows the global default again.

        Distinct from setting it to 0: writing 0 pins the track at zero forever and
        makes it silently ignore any global offset set later.
        """
        if self.track_label:
            self.settings["track_offsets"].pop(self.track_label, None)
        config.save(self.settings)

    def _promote_offset_to_global(self):
        """Make the current value the default, and stop overriding it here."""
        self.settings["offset_ms"] = self._offset_ms()
        self._clear_track_offset()

    def _current_position(self):
        position = self.anchor_position
        if self.playing:
            position += time.monotonic() - self.anchor_clock
        if self.duration:
            position = min(position, self.duration)
        # A positive offset holds each line back, so subtract it from the clock
        # we look the lyric up with.
        return position - self._offset_ms() / 1000.0

    def _render(self):
        if not self.lyric_lines:
            self._set_lines("", self.status_text, "")
            return
        index = lyrics.line_index_at(self.lyric_lines, self._current_position())
        get = lambda i: self.lyric_lines[i][1] if 0 <= i < len(self.lyric_lines) else ""
        # The hint borrows the upper line for a few seconds instead of adding
        # any permanent chrome.
        above = self._hint_text() or get(index - 1)
        self._set_lines(above, get(index) or "♪", get(index + 1))

    def _text_width(self):
        margins = self.layout().contentsMargins()
        return max(60, self.width() - margins.left() - margins.right())

    def _set_lines(self, previous, current, following):
        texts = (previous, current, following)
        if texts == self._shown:
            return
        self._shown = texts

        width = self._text_width()
        # The neighbours are single-row, so they get elided rather than wrapped.
        for label, text in ((self.labels[0], previous), (self.labels[2], following)):
            metrics = QFontMetrics(label.font())
            label.setText(metrics.elidedText(text, Qt.ElideRight, width))
        self.labels[1].setText(current)
        self._fit_main_font(current, width)

    def _fit_main_font(self, text, width):
        """Shrink the current line just enough to fit, never below MIN_FIT_RATIO.

        Wrapping onto three or four rows can outgrow the box at large font sizes.
        Clipping the lyric is the worst outcome, so the chosen size is treated as a
        maximum rather than a fixed value.
        """
        chosen = self.settings["font_size"]
        floor = max(10, int(chosen * MIN_FIT_RATIO))
        available = self.labels[1].height()
        if not text or available <= 0:
            return

        font = QFont(self.labels[1].font())
        for size in range(chosen, floor - 1, -1):
            font.setPointSize(size)
            needed = QFontMetrics(font).boundingRect(
                0, 0, width, 10000, Qt.TextWordWrap | Qt.AlignHCenter, text
            ).height()
            if needed <= available or size == floor:
                if self.labels[1].font().pointSize() != size:
                    self.labels[1].setFont(font)
                return

    def resizeEvent(self, event):
        # Elision and wrapping both depend on the width, so redo them.
        self._shown = None
        super().resizeEvent(event)

    # ---------- move / resize, driven by the handle ----------

    def begin_move(self, anchor):
        self._drag_anchor = anchor
        self._start_geometry = self.geometry()
        # Shown while moving as well as resizing: it is the only cue to where the
        # box's edges actually are while you place it.
        self._show_outline()

    def begin_resize(self, anchor):
        self._drag_anchor = anchor
        self._start_geometry = self.geometry()
        self._show_outline()

    def move_to(self, cursor):
        if self._drag_anchor is None:
            return
        delta = cursor - self._drag_anchor
        self.move(self._start_geometry.topLeft() + delta)

    def resize_to(self, cursor):
        """Drag the top-left corner; the bottom-right edge stays put."""
        if self._drag_anchor is None:
            return
        start = self._start_geometry
        right, bottom = start.right(), start.bottom()
        delta = cursor - self._drag_anchor
        # right()/bottom() are the last pixel, not one past it, hence the +1.
        left = min(start.left() + delta.x(), right - MIN_WIDTH + 1)
        top = min(start.top() + delta.y(), bottom - MIN_HEIGHT + 1)
        self.setGeometry(QRect(left, top, right - left + 1, bottom - top + 1))
        self._show_outline()

    def end_drag(self):
        self._drag_anchor = None
        self._start_geometry = None
        self._persist_geometry()
        if self._outline_visible:
            self.outline_timer.start(OUTLINE_LINGER_MS)

    def _show_outline(self):
        self.outline_timer.stop()
        if not self._outline_visible:
            # Called on every mouse move during a drag. setGeometry already
            # repaints, and each repaint re-blurs three shadowed labels, so only
            # force one when the flag actually flips.
            self._outline_visible = True
            self.update()

    def _hide_outline(self):
        self._outline_visible = False
        self.update()

    def _persist_geometry(self):
        self.settings["window_x"] = self.x()
        self.settings["window_y"] = self.y()
        self.settings["window_w"] = self.width()
        self.settings["window_h"] = self.height()
        config.save(self.settings)

    # ---------- menu ----------

    def show_menu(self, global_point):
        menu = QMenu(self)
        menu.setStyleSheet(theme.menu_stylesheet(self.palette_colors))

        info = QLabel(self._match_summary())
        info_action = QWidgetAction(menu)
        info_action.setDefaultWidget(info)
        menu.addAction(info_action)
        menu.addSeparator()

        self._add_slider(
            menu,
            lambda value: f"  歌詞大小  {value} pt  ",
            12,
            80,
            self.settings["font_size"],
            self._on_font_size_changed,
        )

        menu.addSeparator()
        limit = self._offset_limit()
        offset_slider = self._add_slider(
            menu,
            self._offset_caption,
            -limit,
            limit,
            max(-limit, min(limit, self._offset_ms())),
            self._set_offset_ms,
            step=OFFSET_SNAP_MS,
            snap=OFFSET_SNAP_MS,
        )

        def nudge(delta):
            def apply():
                offset_slider.setValue(
                    max(-limit, min(limit, offset_slider.value() + delta))
                )
            return apply

        self._add_buttons(menu, [
            ("−100", nudge(-100)),
            ("−10", nudge(-10)),
            ("歸零", lambda: offset_slider.setValue(0)),
            ("+10", nudge(10)),
            ("+100", nudge(100)),
        ])

        hint = QLabel("  框有焦點時，左右方向鍵也可 ±100 ms  ")
        hint_action = QWidgetAction(menu)
        hint_action.setDefaultWidget(hint)
        menu.addAction(hint_action)

        wide = self.settings["offset_range_ms"] >= OFFSET_RANGES[1]
        span = QAction(
            f"校正範圍改為 ±{OFFSET_RANGES[0] / 1000:g}s" if wide
            else f"校正範圍改為 ±{OFFSET_RANGES[1] / 1000:g}s", menu
        )
        span.triggered.connect(self._toggle_offset_range)
        menu.addAction(span)

        if self.candidates:
            menu.addSeparator()
            index = self._chosen_index()
            total = len(self.candidates)
            if index is None:
                nxt = QAction(f"改用第 1 個歌詞來源（共 {total} 個）", menu)
            elif index + 1 < total:
                upcoming = self.candidates[index + 1]
                # Say what the next one is before switching to it — cycling blind
                # through a dozen sources to find one with a timeline is the thing
                # this list was widened to avoid.
                nxt = QAction(
                    f"這首不對，換下一個（{index + 2}/{total}：{upcoming['artist']}"
                    f"{'，有時間軸' if upcoming['synced'] else '，無時間軸'}）",
                    menu,
                )
            else:
                nxt = QAction("這首不對，設為不顯示歌詞", menu)
            nxt.triggered.connect(self.next_candidate)
            menu.addAction(nxt)

            reset = QAction("重設歌詞來源選擇", menu)
            reset.setEnabled(self.track_label in self.settings["match_choices"])
            reset.triggered.connect(self.reset_choice)
            menu.addAction(reset)

        if self.last_now is not None:
            research = QAction("重新搜尋歌詞（忽略快取）", menu)
            # Not a bare connect: triggered passes `checked`, which would land in
            # `keep` and silently decide whether the screen is cleared.
            research.triggered.connect(lambda: self.refetch())
            menu.addAction(research)

        menu.addSeparator()
        use_global = QAction("此首改用全域預設", menu)
        use_global.setEnabled(self.track_label in self.settings["track_offsets"])
        use_global.triggered.connect(self._clear_track_offset)
        menu.addAction(use_global)

        make_global = QAction("此校正值套用為全域預設", menu)
        make_global.triggered.connect(self._promote_offset_to_global)
        menu.addAction(make_global)

        menu.addSeparator()
        flip = QAction(
            "切換為黑色" if self.settings["ink"] == "white" else "切換為白色", menu
        )
        flip.triggered.connect(self._toggle_ink)
        menu.addAction(flip)

        lock = QAction("解鎖位置" if self.settings["locked"] else "鎖定位置", menu)
        lock.triggered.connect(self._toggle_lock)
        menu.addAction(lock)

        quit_action = QAction("關閉", menu)
        quit_action.triggered.connect(self.close)
        menu.addAction(quit_action)

        menu.exec(self._menu_position(menu, global_point))
        config.save(self.settings)

    def _menu_position(self, menu, requested):
        """Place the menu clear of the lyrics box, and inside the screen.

        Measured at the default sizes, the menu is 706x317 against a 489x169 box —
        wider and nearly twice as tall. Opening it over the lyrics meant the timing
        slider could not be judged while dragging, which is most of why it was hard
        to tune: the feedback loop was cut.
        """
        size = menu.sizeHint()
        box = self.frameGeometry()
        screen = QApplication.screenAt(box.center()) or QApplication.primaryScreen()
        area = screen.availableGeometry()

        left = min(max(requested.x(), area.left()), area.right() - size.width())
        candidates = [
            QPoint(left, box.bottom() + MENU_GAP),          # below
            QPoint(left, box.top() - MENU_GAP - size.height()),  # above
            QPoint(box.right() + MENU_GAP, box.top()),      # right
            QPoint(box.left() - MENU_GAP - size.width(), box.top()),  # left
        ]
        for point in candidates:
            rect = QRect(point, size)
            if area.contains(rect) and not rect.intersects(box):
                return point

        # Nothing fits beside the box: keep it on screen and accept the overlap.
        return QPoint(
            min(max(requested.x(), area.left()), max(area.right() - size.width(), area.left())),
            min(max(requested.y(), area.top()), max(area.bottom() - size.height(), area.top())),
        )

    def _match_summary(self):
        """Where the current lyrics came from. Shown in the menu, always available."""
        if not self.match:
            if self.candidates:
                synced, total = self._timeline_summary()
                return (
                    f"  已設為不顯示（共 {total} 個來源可選，{synced} 個有時間軸）  "
                )
            return (
                "  尚無歌詞來源  \n"
                f"  Windows 媒體狀態：{source.last_status}  \n"
                f"  Spotify 程序：{'執行中' if source.spotify_running() else '未執行'}  "
            )
        mark = "△ 模糊配對" if self.match["loose"] else "○ 精準配對"
        gap = self.match["duration_delta"]
        synced, total = self._timeline_summary()
        position = f"{(self._chosen_index() or 0) + 1}/{total}"
        timeline = "有時間軸" if self.match["synced"] else (
            "無時間軸" + (f"，另有 {synced} 個來源有" if synced else "")
        )
        return (
            f"  {mark}（{self.match['how']}）· 來源 {position} · {timeline}\n"
            f"  {self.match['artist']} - {self.match['track']}\n"
            f"  來源專輯：{self.match['album'] or '（無）'}\n"
            f"  長度差：{gap:+.1f}s  "
        )

    def _add_slider(self, menu, caption, minimum, maximum, value, on_change,
                    step=1, snap=0):
        """A labelled slider row inside a QMenu.

        `snap` quantises dragging. Qt applies singleStep to the keyboard and wheel
        only — a drag maps pixels straight onto the range, which at the old ±5 s
        width meant 48 ms per pixel and values like 1699 ms that no one chose.
        """
        header = QLabel(caption(value))
        header_action = QWidgetAction(menu)
        header_action.setDefaultWidget(header)
        menu.addAction(header_action)

        slider = QSlider(Qt.Horizontal, minimum=minimum, maximum=maximum)
        slider.setSingleStep(step)
        slider.setPageStep(step * 4)
        slider.setValue(value)
        slider.setFixedWidth(SLIDER_WIDTH)

        def changed(new):
            # Only while the handle is actually being dragged. Snapping a
            # programmatic change would swallow the ±10 ms nudge buttons, which
            # exist precisely to reach values a drag cannot.
            if snap and slider.isSliderDown() and new % snap:
                slider.setValue(round(new / snap) * snap)  # re-enters, snapped
                return
            on_change(new)
            header.setText(caption(new))

        slider.valueChanged.connect(changed)
        slider_action = QWidgetAction(menu)
        slider_action.setDefaultWidget(slider)
        menu.addAction(slider_action)
        return slider

    def _add_buttons(self, menu, buttons):
        """A row of small buttons inside a QMenu.

        Real widgets rather than QActions, so a click adjusts the value without
        closing the menu — nudging is useless if every press dismisses it.
        """
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 2, 8, 6)
        layout.setSpacing(4)
        for label, handler in buttons:
            button = QPushButton(label)
            button.setFixedWidth((SLIDER_WIDTH - 4 * 4) // len(buttons))
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _=False, fn=handler: fn())
            layout.addWidget(button)
        action = QWidgetAction(menu)
        action.setDefaultWidget(row)
        menu.addAction(action)

    def _on_font_size_changed(self, value):
        self.settings["font_size"] = value
        self._apply_fonts()  # no stylesheet or shadow rebuild per slider step

    def _toggle_ink(self):
        self.settings["ink"] = theme.other(self.settings["ink"])
        self._apply_theme()
        config.save(self.settings)

    def _toggle_lock(self):
        self.settings["locked"] = not self.settings["locked"]
        config.save(self.settings)

    # ---------- keyboard ----------

    def keyPressEvent(self, event):
        """Arrow keys nudge the offset by 100 ms while the widget has focus."""
        if event.key() == Qt.Key_Left:
            self._set_offset_ms(self._offset_ms() - 100)
        elif event.key() == Qt.Key_Right:
            self._set_offset_ms(self._offset_ms() + 100)
        else:
            return super().keyPressEvent(event)
        config.save(self.settings)

    def closeEvent(self, event):
        self._persist_geometry()
        self.tick.stop()
        self.watcher.stop()
        # quit() cannot pre-empt a fetch already inside requests, so the fetcher is
        # told to stop between attempts. terminate() is the last resort: letting the
        # interpreter tear down a running QThread aborts the process, which for a
        # pythonw app means a silent crash or an orphan left in Task Manager.
        self.fetcher.stop()
        self.fetch_thread.quit()
        if not self.fetch_thread.wait(3000):
            self.fetch_thread.terminate()
            self.fetch_thread.wait(1000)
        QApplication.quit()
        event.accept()
