#!/usr/bin/env python3
# Часы Gotham и строка трека Audacious. Не часть Джарвиса.
# Окно без рамки, под остальными окнами, перетаскивается мышью.

from __future__ import annotations

import json
import locale
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter
from PySide6.QtWidgets import QApplication, QWidget

locale.setlocale(locale.LC_TIME, "")

_DIR = Path.home() / ".conky"
_POS_PATH = _DIR / "gotham_qt.pos"
_LOCK_PATH = _DIR / "gotham_qt.lock"
_TRACK_WIDTH = 720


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


def current_track() -> str:
    """Та же строка, что muzinfo-now.sh: пусто, если Audacious не запущен."""
    if subprocess.run(["pgrep", "-x", "audacious"], capture_output=True).returncode != 0:
        return ""
    artist = _run(["audtool", "--current-song-tuple-data", "artist"])
    title = _run(["audtool", "--current-song-tuple-data", "title"])
    artist_l = artist.lower()
    if title and (
        artist.startswith("Nashe")
        or artist.startswith("Наше")
        or "Songs" in artist
        or "Radio" in artist
        or "радио" in artist_l
        or " - " in title
    ):
        return title
    if artist and title:
        return f"{artist} — {title}"
    if title:
        return title
    if artist:
        return artist
    raw = _run(["audtool", "--current-song"])
    raw = re.sub(r" - [^ ]*hostingradio\.ru", "", raw)
    raw = re.sub(r"^Nashe Songs - ", "", raw)
    return raw.strip()


class GothamClock(QWidget):
    track_changed = Signal(str)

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
        self._track = ""
        self._stamp = ""
        self._drag: QPoint | None = None
        self._placed = False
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
            self.track_changed.emit(text)
            time.sleep(1.0)

    def _set_track(self, text: str) -> None:
        if text == self._track:
            return
        self._track = text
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
            height += track_m.height()
            shown = track_m.elidedText(self._track, Qt.TextElideMode.ElideRight, _TRACK_WIDTH)
            width = max(width, 24 + track_m.horizontalAdvance(shown))
        self.resize(max(width, 480), height)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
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

        if self._track:
            painter.setFont(track_font)
            track_m = painter.fontMetrics()
            shown = track_m.elidedText(self._track, Qt.TextElideMode.ElideRight, _TRACK_WIDTH)
            track_w = track_m.horizontalAdvance(shown)
            track_base = week_base + week_m.descent() + track_m.ascent()
            painter.setPen(QColor("#C0C0C0"))
            painter.drawText((self.width() - track_w) // 2, track_base, shown)
        painter.end()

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

    def _load_pos(self) -> tuple[int, int] | None:
        try:
            data = json.loads(_POS_PATH.read_text(encoding="utf-8"))
            x, y = int(data["x"]), int(data["y"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        # Центр окна должен лежать на экране. ±80 пускал часы «на стык» и они
        # пропадали с большого монитора на ноутбук.
        cx = x + max(40, self.width() // 2)
        cy = y + max(16, self.height() // 3)
        for screen in QGuiApplication.screens():
            if screen.geometry().contains(cx, cy):
                return x, y
        return None

    def _save_pos(self) -> None:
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

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag)
            self.lower()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = None
            self._save_pos()
            self.lower()
            self._skip_dock()
            event.accept()


def _lock() -> None:
    handle = open(_LOCK_PATH, "a", encoding="utf-8")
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
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
