#!/usr/bin/env python3
# Часы Gotham, погода и строка трека Audacious. Не часть Джарвиса.
# Окно без рамки, под остальными окнами, перетаскивается мышью.
# Клик по полоске — перемотка; ‹ › — предыдущий / следующий трек.
# ПКМ — меню: показать или спрятать погоду.

from __future__ import annotations

import json
import locale
import logging
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QGuiApplication, QPainter
from PySide6.QtWidgets import QApplication, QMenu, QWidget

locale.setlocale(locale.LC_TIME, "")

_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "gotham-qt"
_POS_PATH = _DIR / "gotham_qt.pos"
_LOCK_PATH = _DIR / "gotham_qt.lock"
_LEGACY_POS = Path.home() / ".conky" / "gotham_qt.pos"
_TRACK_WIDTH = 720
_BTN_GAP = 8
_BAR_H = 3
_BAR_GAP = 6
_BAR_HIT_PAD = 10
_DRAG_SLOP = 4
_TICK_W = 10
_TICK_H = 4
# Риски + зазоры + минимальная полоска — иначе на коротком названии всё слипается.
_TRACK_CTRL_MIN = _TICK_W * 2 + _BTN_GAP * 2 + 8


def _ensure_dir() -> None:
    try:
        _DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    # Старый путь от Conky — один раз переносим позицию.
    if _POS_PATH.exists():
        return
    try:
        if _LEGACY_POS.is_file():
            _POS_PATH.write_text(_LEGACY_POS.read_text(encoding="utf-8"), encoding="utf-8")
    except OSError:
        pass


def _run(args: list[str]) -> str:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=0.6,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0:
        return ""
    return (result.stdout or "").strip()


def _audacious_running() -> bool:
    try:
        return (
            subprocess.run(
                ["pgrep", "-x", "audacious"],
                capture_output=True,
                timeout=0.6,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


_SEP = re.compile(r"\s+[-–—]\s+")
_PARENS = re.compile(r"\s*[\(\[\{][^)\]\}]*[\)\]\}]")
_SOURCE_TAIL = re.compile(
    r"(?i)\s*[-–—]\s*\S*hostingradio\.ru\S*"
    r"|\s*[-–—]\s*nashe songs\s*"
)
_SOURCE_ARTIST = re.compile(
    r"(?i)^(nashe|наше)(\s|$)|(^|.*\s)(songs|radio|радио|hostingradio)(\s|$)"
    r"|^музыка$|^music$|^unknown( artist)?$|^various( artists)?$"
)


def _strip_parens(text: str) -> str:
    """Убирает (...) / [...] / {...} и лишние пробелы/дефисы по краям."""
    out = text
    prev = None
    while prev != out:
        prev = out
        out = _PARENS.sub("", out)
    return re.sub(r"\s{2,}", " ", out).strip(" \t-–—")


def _clean_piece(text: str) -> str:
    text = _SOURCE_TAIL.sub("", text or "")
    text = re.sub(r"(?i)^nashe songs\s*[-–—]\s*", "", text)
    return _strip_parens(text)


def _is_source_artist(artist: str) -> bool:
    artist = artist.strip()
    return not artist or _SOURCE_ARTIST.search(artist) is not None


def _split_artist_title(text: str) -> tuple[str, str] | None:
    parts = [p.strip() for p in _SEP.split(text) if p.strip()]
    if len(parts) < 2:
        return None
    # «Музыка - Jarvis - Artist - Title» → берём две последние осмысленные части.
    while len(parts) > 2 and _is_source_artist(parts[0]):
        parts.pop(0)
    if len(parts) == 2:
        return parts[0], parts[1]
    if len(parts) > 2:
        return parts[-2], parts[-1]
    return None


def _format_track(artist: str, title: str) -> str:
    artist = _clean_piece(artist)
    title = _clean_piece(title)
    embedded = _split_artist_title(title) if title else None

    if embedded and _is_source_artist(artist):
        # Станция/папка в artist, а в title уже «Исполнитель - Песня».
        artist, title = embedded
    elif _is_source_artist(artist):
        artist = ""
    elif (
        embedded
        and artist
        and _SEP.split(title, maxsplit=1)[0].strip().lower() == artist.lower()
    ):
        # Теги вида artist=X, title=«X - Song».
        artist, title = embedded

    if artist and title:
        return f"{artist} — {title}"
    return title or artist


def current_track() -> str:
    """Исполнитель — песня; без источников и без скобок в названии."""
    if not _audacious_running():
        return ""
    artist = _run(["audtool", "--current-song-tuple-data", "artist"])
    title = _run(["audtool", "--current-song-tuple-data", "title"])
    formatted = _format_track(artist, title)
    if formatted:
        return formatted

    filename = _run(["audtool", "--current-song-filename"])
    if filename:
        stem = _clean_piece(Path(filename).stem)
        embedded = _split_artist_title(stem)
        if embedded:
            return f"{embedded[0]} — {embedded[1]}"
        if stem:
            return stem

    raw = _clean_piece(_run(["audtool", "--current-song"]))
    embedded = _split_artist_title(raw)
    if embedded:
        return f"{embedded[0]} — {embedded[1]}"
    return raw


def playback_progress() -> tuple[float, float]:
    """(позиция_сек, длина_сек). Для радио длина часто 0."""
    if not _audacious_running():
        return 0.0, 0.0
    try:
        pos = float(_run(["audtool", "--current-song-output-length-seconds"]) or 0)
        length = float(_run(["audtool", "--current-song-length-seconds"]) or 0)
    except ValueError:
        return 0.0, 0.0
    return max(0.0, pos), max(0.0, length)


def seek_to(seconds: float) -> None:
    _run(["audtool", "--playback-seek", str(max(0, int(round(seconds))))])


def playlist_prev() -> None:
    _run(["audtool", "--playlist-reverse"])


def playlist_next() -> None:
    _run(["audtool", "--playlist-advance"])


_MENU_QSS = """
QMenu {
    background-color: #161616;
    color: #EAEAEA;
    border: 1px solid #3a3a3a;
    padding: 4px 0;
    font-family: "Adwaita Sans";
    font-size: 14px;
}
QMenu::item {
    padding: 6px 18px 6px 28px;
    background: transparent;
}
QMenu::item:selected {
    background-color: #2a2a2a;
    color: #FFA300;
}
QMenu::indicator {
    width: 12px;
    height: 12px;
    left: 8px;
}
QMenu::indicator:non-exclusive:checked {
    background: #FFA300;
    border: 1px solid #FFA300;
}
QMenu::indicator:non-exclusive:unchecked {
    background: transparent;
    border: 1px solid #8a8a8a;
}
"""


def build_weather_menu(enabled: bool, on_toggle) -> QMenu:
    """Меню часов. on_toggle(bool) — новое состояние пункта «Погода»."""
    menu = QMenu()
    menu.setStyleSheet(_MENU_QSS)
    action = QAction("Погода", menu)
    action.setCheckable(True)
    action.blockSignals(True)
    action.setChecked(enabled)
    action.blockSignals(False)
    action.toggled.connect(on_toggle)
    menu.addAction(action)
    return menu


class GothamClock(QWidget):
    # text, position_sec, length_sec
    track_changed = Signal(str, float, float)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Gotham")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnBottomHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._track = ""
        self._pos_sec = 0.0
        self._len_sec = 0.0
        self._stamp = ""
        self._drag: QPoint | None = None
        self._press_global: QPoint | None = None
        self._pending: str | tuple[str, int] | None = None
        self._placed = False
        self._dragged_by_user = False
        self._prev_rect = QRect()
        self._next_rect = QRect()
        self._bar_rect = QRect()
        self.track_changed.connect(self._set_track)
        self._fit()
        threading.Thread(target=self._track_loop, name="gotham-track", daemon=True).start()
        clock = QTimer(self)
        clock.timeout.connect(self._tick)
        clock.start(1000)
        app = QGuiApplication.instance()
        if app is not None:
            app.screenRemoved.connect(self._bring_back)
            app.screenAdded.connect(self._bring_back)

    def _track_loop(self) -> None:
        while True:
            text = current_track()
            pos, length = playback_progress() if text else (0.0, 0.0)
            self.track_changed.emit(text, pos, length)
            time.sleep(1.0)

    def _set_track(self, text: str, pos: float, length: float) -> None:
        changed = text != self._track
        self._track = text
        self._pos_sec = pos
        self._len_sec = length
        if changed:
            self._fit()
        self.update()

    def _tick(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d%H%M")
        if stamp == self._stamp:
            return
        self._stamp = stamp
        self._fit()
        self.update()

    def _fonts(self):
        time_font = QFont("Impact")
        time_font.setPixelSize(106)
        day_font = QFont("GE Inspira")
        day_font.setPixelSize(42)
        month_font = QFont("GE Inspira")
        month_font.setPixelSize(22)
        week_font = QFont("GE Inspira")
        week_font.setPixelSize(58)
        track_font = QFont("Adwaita Sans")
        track_font.setPixelSize(20)
        track_font.setWeight(QFont.Weight.Light)
        return time_font, day_font, month_font, week_font, track_font

    def _parts(self):
        now = datetime.now()
        week = now.strftime("%A")
        if week:
            week = week[:1].upper() + week[1:]
        return (
            now.strftime("%H:%M"),
            now.strftime("%d").lstrip("0") or "0",
            now.strftime("%B %Y"),
            week,
        )

    def _fit(self) -> None:
        time_font, day_font, month_font, week_font, track_font = self._fonts()
        hhmm, day, month_year, week = self._parts()
        time_m = QFontMetrics(time_font)
        day_m = QFontMetrics(day_font)
        month_m = QFontMetrics(month_font)
        week_m = QFontMetrics(week_font)
        track_m = QFontMetrics(track_font)
        date_w = day_m.horizontalAdvance(day + " ") + month_m.horizontalAdvance(month_year)
        block_w = max(date_w, week_m.horizontalAdvance(week))
        width = 12 + time_m.horizontalAdvance(hhmm) + 18 + block_w + 16
        block_h = day_m.height() + 6 + week_m.height()
        height = 10 + max(time_m.height(), block_h) + 8
        if self._track:
            shown = track_m.elidedText(self._track, Qt.TextElideMode.ElideRight, _TRACK_WIDTH)
            track_w = max(track_m.horizontalAdvance(shown), _TRACK_CTRL_MIN)
            # Риски и полоска укладываются в ширину названия (не уже минимума).
            width = max(width, 24 + track_w)
            height += track_m.height() + _BAR_GAP + max(_BAR_H, _TICK_H)
        self.resize(max(width, 480), height)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        time_font, day_font, month_font, week_font, track_font = self._fonts()
        hhmm, day, month_year, week = self._parts()
        time_m = QFontMetrics(time_font)
        day_m = QFontMetrics(day_font)
        month_m = QFontMetrics(month_font)
        week_m = QFontMetrics(week_font)

        left = 12
        block_h = day_m.height() + 6 + week_m.height()
        top = 8 + max(0, (time_m.height() - block_h) // 2)
        time_top = 8 + max(0, (block_h - time_m.height()) // 2)
        time_base = time_top + time_m.ascent()
        painter.setFont(time_font)
        painter.setPen(QColor("#EAEAEA"))
        painter.drawText(left, time_base, hhmm)

        date_x = left + time_m.horizontalAdvance(hhmm) + 18
        day_base = top + day_m.ascent()
        painter.setFont(day_font)
        painter.setPen(QColor("#FFA300"))
        painter.drawText(date_x, day_base, day)

        month_x = date_x + day_m.horizontalAdvance(day + " ")
        month_base = day_base - 2
        painter.setFont(month_font)
        painter.setPen(QColor("#EAEAEA"))
        painter.drawText(month_x, month_base, month_year)

        week_base = top + day_m.height() + 6 + week_m.ascent()
        painter.setFont(week_font)
        painter.drawText(date_x, week_base, week)

        self._prev_rect = QRect()
        self._next_rect = QRect()
        self._bar_rect = QRect()

        if self._track:
            painter.setFont(track_font)
            track_m = painter.fontMetrics()
            shown = track_m.elidedText(self._track, Qt.TextElideMode.ElideRight, _TRACK_WIDTH)
            text_w = track_m.horizontalAdvance(shown)
            ctrl_w = max(text_w, _TRACK_CTRL_MIN)
            # Название по центру контрольной зоны; риски по её краям, полоска между ними.
            track_x = (self.width() - ctrl_w) // 2
            text_x = track_x + (ctrl_w - text_w) // 2
            track_base = week_base + week_m.descent() + track_m.ascent()
            bar_y = track_base + track_m.descent() + _BAR_GAP
            tick_y = bar_y + (_BAR_H - _TICK_H) // 2
            prev_x = track_x
            next_x = track_x + ctrl_w - _TICK_W
            bar_x = prev_x + _TICK_W + _BTN_GAP
            bar_w = max(8, next_x - _BTN_GAP - bar_x)
            pad_x, pad_y = 6, 10

            self._prev_rect = QRect(
                prev_x - pad_x, tick_y - pad_y, _TICK_W + pad_x * 2, _TICK_H + pad_y * 2
            )
            self._next_rect = QRect(
                next_x - pad_x, tick_y - pad_y, _TICK_W + pad_x * 2, _TICK_H + pad_y * 2
            )
            self._bar_rect = QRect(bar_x, bar_y, bar_w, _BAR_H)

            painter.setPen(QColor("#C0C0C0"))
            painter.drawText(text_x, track_base, shown)

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 40))
            painter.drawRoundedRect(self._bar_rect, 1, 1)
            if self._len_sec > 1.0:
                ratio = min(1.0, self._pos_sec / self._len_sec)
                fill = QRect(bar_x, bar_y, max(2, int(bar_w * ratio)), _BAR_H)
                painter.setBrush(QColor("#C0C0C0"))
                painter.drawRoundedRect(fill, 1, 1)

            painter.setBrush(QColor("#6E6E6E"))
            painter.drawRoundedRect(prev_x, tick_y, _TICK_W, _TICK_H, 1, 1)
            painter.drawRoundedRect(next_x, tick_y, _TICK_W, _TICK_H, 1, 1)
        painter.end()

    def _hit_action(self, local: QPoint) -> str | tuple[str, int] | None:
        if not self._track:
            return None
        if self._prev_rect.contains(local):
            return "prev"
        if self._next_rect.contains(local):
            return "next"
        bar_hit = self._bar_rect.adjusted(0, -_BAR_HIT_PAD, 0, _BAR_HIT_PAD)
        if bar_hit.contains(local) and self._len_sec > 1.0:
            return ("seek", local.x())
        return None

    def _run_action(self, action: str | tuple[str, int]) -> None:
        # audtool в фоне — клик не подвисает на UI-потоке.
        bar_x = self._bar_rect.x()
        bar_w = self._bar_rect.width()
        len_sec = self._len_sec

        def work() -> None:
            if action == "prev":
                playlist_prev()
            elif action == "next":
                playlist_next()
            elif isinstance(action, tuple) and action[0] == "seek":
                if bar_w <= 0 or len_sec <= 0:
                    return
                ratio = (action[1] - bar_x) / bar_w
                ratio = max(0.0, min(1.0, ratio))
                seek_to(len_sec * ratio)
            text = current_track()
            pos, length = playback_progress() if text else (0.0, 0.0)
            self.track_changed.emit(text, pos, length)

        threading.Thread(target=work, name="gotham-action", daemon=True).start()

    def _default_pos(self) -> tuple[int, int]:
        # Ноутбук снизу в раскладке, не верхний HDMI. Без сдвига −80 — ровно центр.
        screens = QGuiApplication.screens()
        screen = max(screens, key=lambda item: item.geometry().y()) if screens else None
        if screen is None:
            return 40, 30
        geo = screen.geometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + 30
        return x, y

    def _remembered_pos(self) -> tuple[int, int] | None:
        try:
            data = json.loads(_POS_PATH.read_text(encoding="utf-8"))
            return int(data["x"]), int(data["y"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _pos_on_screen(self, x: int, y: int) -> bool:
        # Центр окна должен лежать на экране. ±80 пускал часы «на стык» и они
        # пропадали с большого монитора на ноутбук.
        cx = x + max(40, self.width() // 2)
        cy = y + max(16, self.height() // 3)
        return any(
            screen.geometry().contains(cx, cy) for screen in QGuiApplication.screens()
        )

    def _load_pos(self) -> tuple[int, int] | None:
        saved = self._remembered_pos()
        if saved and self._pos_on_screen(*saved):
            return saved
        return None

    def _save_pos(self) -> None:
        _ensure_dir()
        try:
            _POS_PATH.write_text(
                json.dumps({"x": self.x(), "y": self.y()}),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _bring_back(self, *_args) -> None:
        QTimer.singleShot(400, self._ensure_on_screen)

    def _ensure_on_screen(self) -> None:
        # Экран может появиться на долю секунды позже старта. Тогда сохранённая
        # точка снова годится — возвращаем окно, если его ещё не перетаскивали.
        saved = self._remembered_pos()
        if saved and self._pos_on_screen(*saved) and not self._dragged_by_user:
            if (self.x(), self.y()) != saved:
                self.move(*saved)
                self.lower()
            return
        point = QPoint(self.x() + 40, self.y() + 20)
        if any(screen.geometry().contains(point) for screen in QGuiApplication.screens()):
            return
        self.move(*self._default_pos())
        self.lower()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._placed:
            self.move(*(self._load_pos() or self._default_pos()))
            self._placed = True
        self.lower()
        QTimer.singleShot(0, self._skip_dock)
        QTimer.singleShot(300, self._skip_dock)

    def _skip_dock(self) -> None:
        """На всех столах, вне дока, слой ниже окон — как виджет Джарвиса, но не поверх."""
        try:
            import ctypes
        except OSError:
            return
        try:
            x11 = ctypes.CDLL("libX11.so.6")
        except OSError:
            return
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XSendEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_long,
            ctypes.c_void_p,
        ]
        x11.XChangeProperty.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]

        class _Ev(ctypes.Structure):
            _fields_ = [
                ("type", ctypes.c_int),
                ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong),
                ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int),
                ("data", ctypes.c_long * 5),
            ]

        display = x11.XOpenDisplay(None)
        if not display:
            return
        try:
            def atom(name: bytes) -> int:
                return x11.XInternAtom(display, name, 0)

            window = int(self.winId())
            root = x11.XDefaultRootWindow(display)
            mask = (1 << 20) | (1 << 19)

            def send(action: int, first: bytes, second: bytes = b"") -> None:
                event = _Ev()
                event.type = 33
                event.display = display
                event.window = window
                event.message_type = atom(b"_NET_WM_STATE")
                event.format = 32
                event.data[0] = action
                event.data[1] = atom(first)
                event.data[2] = atom(second) if second else 0
                event.data[3] = 1
                x11.XSendEvent(display, root, 0, mask, ctypes.byref(event))

            # 0xFFFFFFFF = все рабочие столы (EWMH).
            desktop = ctypes.c_ulong(0xFFFFFFFF)
            xa_cardinal = atom(b"CARDINAL")
            x11.XChangeProperty(
                display,
                window,
                atom(b"_NET_WM_DESKTOP"),
                xa_cardinal,
                32,
                0,  # PropModeReplace
                ctypes.byref(desktop),
                1,
            )
            send(0, b"_NET_WM_STATE_DEMANDS_ATTENTION")
            send(1, b"_NET_WM_STATE_SKIP_TASKBAR", b"_NET_WM_STATE_SKIP_PAGER")
            send(1, b"_NET_WM_STATE_STICKY")
            send(1, b"_NET_WM_STATE_BELOW")
            x11.XFlush(display)
        finally:
            x11.XCloseDisplay(display)

    def _toggle_weather(self, checked: bool) -> None:
        from weather_qt import set_weather_enabled

        set_weather_enabled(checked)
        board = getattr(self, "weather_board", None)
        if board is not None:
            board.set_enabled(checked)

    def _show_weather_menu(self, global_pos: QPoint) -> None:
        from weather_qt import weather_enabled

        menu = build_weather_menu(weather_enabled(), self._toggle_weather)
        menu.exec(global_pos)
        self.lower()
        QTimer.singleShot(0, self._skip_dock)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self._show_weather_menu(event.globalPosition().toPoint())
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        local = event.position().toPoint()
        action = self._hit_action(local)
        self._press_global = event.globalPosition().toPoint()
        if action is not None:
            self._pending = action
            self._drag = None
        else:
            self._pending = None
            self._drag = self._press_global - self.frameGeometry().topLeft()
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() != Qt.MouseButton.LeftButton:
            return
        global_pos = event.globalPosition().toPoint()
        if self._press_global is not None and self._pending is not None:
            if (global_pos - self._press_global).manhattanLength() > _DRAG_SLOP:
                # Ушли с кнопки — тащим окно, действие отменяем.
                self._pending = None
                self._drag = self._press_global - self.frameGeometry().topLeft()
        if self._drag is not None:
            self.move(global_pos - self._drag)
            self.lower()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        moved = False
        if self._press_global is not None:
            moved = (
                event.globalPosition().toPoint() - self._press_global
            ).manhattanLength() > _DRAG_SLOP
        if self._pending is not None and not moved:
            self._run_action(self._pending)
        elif self._drag is not None and moved:
            self._dragged_by_user = True
            self._save_pos()
            self._skip_dock()
        self._pending = None
        self._drag = None
        self._press_global = None
        self.lower()
        event.accept()


def _lock() -> None:
    _ensure_dir()
    try:
        handle = open(_LOCK_PATH, "a", encoding="utf-8")
    except OSError:
        sys.exit(1)
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(0)
    # Держим файл открытым, иначе блокировка снимется.
    globals()["_LOCK_HANDLE"] = handle


def main() -> None:
    _lock()
    app = QApplication(sys.argv)
    window = GothamClock()
    window.show()
    window.lower()
    try:
        from weather_qt import WeatherBoard

        window.weather_board = WeatherBoard()
    except Exception:
        logging.exception("[Погода] Виджет не открылся")
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
