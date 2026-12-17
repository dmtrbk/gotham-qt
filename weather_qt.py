#!/usr/bin/env python3
# Погода рядом с часами Gotham. Не часть Джарвиса.
# Окно без рамки, под остальными окнами, перетаскивается мышью.
# Точка: ~/.config/gotham-qt/weather.json, иначе DEFAULT_LAT/LON из VoiceAssistant/.env.

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter
from PySide6.QtWidgets import QApplication, QWidget

_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "gotham-qt"
_POS_PATH = _DIR / "weather_qt.pos"
_CONFIG_PATH = _DIR / "weather.json"
_ENV_PATH = Path.home() / "VoiceAssistant" / ".env"
_LOCK_PATH = _DIR / "weather_qt.lock"
_REFRESH_OK = 15 * 60
_REFRESH_FAIL = 60
_DRAG_SLOP = 4

# Короткие подписи: оранжевое слово справа от температуры, как день у часов.
_SHORT = {
    0: "ясно",
    1: "ясно",
    2: "облачно",
    3: "пасмурно",
    45: "туман",
    48: "туман",
    51: "морось",
    53: "морось",
    55: "морось",
    56: "морось",
    57: "морось",
    61: "дождь",
    63: "дождь",
    65: "ливень",
    66: "дождь",
    67: "дождь",
    71: "снег",
    73: "снег",
    75: "снег",
    77: "снег",
    80: "дождь",
    81: "ливень",
    82: "ливень",
    85: "снег",
    86: "снег",
    95: "гроза",
    96: "гроза",
    99: "гроза",
}

_TEMP_COLOR = "#EAEAEA"
_ACCENT = "#FFA300"
_META_COLOR = "#C0C0C0"


@dataclass(frozen=True)
class WeatherNow:
    temp_c: float
    apparent_c: float | None
    code: int
    wind_kmh: float | None
    today_min: float | None
    today_max: float | None

    @property
    def condition(self) -> str:
        text = _SHORT.get(int(self.code), "облачно")
        return text[:1].upper() + text[1:]


def temp_text(value: float | None) -> str:
    if value is None:
        return "—"
    rounded = int(round(float(value)))
    if rounded > 0:
        return f"+{rounded}°"
    return f"{rounded}°"


def wind_text(speed_kmh: float | None) -> str:
    if speed_kmh is None:
        return ""
    speed_ms = int(float(speed_kmh) / 3.6 + 0.5)
    if speed_ms <= 0:
        return "штиль"
    return f"ветер {speed_ms} м/с"


def detail_line(now: WeatherNow) -> str:
    """Одна строка: ощущается, если сильно отличается, иначе ветер."""
    if now.apparent_c is not None and abs(round(now.apparent_c) - round(now.temp_c)) >= 3:
        return f"ощущается {temp_text(now.apparent_c)}"
    return wind_text(now.wind_kmh)


def range_line(now: WeatherNow) -> str:
    if now.today_min is None or now.today_max is None:
        return ""
    return f"сегодня {temp_text(now.today_min)} … {temp_text(now.today_max)}"


def _num(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_forecast(data: dict) -> WeatherNow | None:
    current = data.get("current") or {}
    temp = _num(current.get("temperature_2m"))
    if temp is None:
        return None
    daily = data.get("daily") or {}
    mins = daily.get("temperature_2m_min") or []
    maxs = daily.get("temperature_2m_max") or []
    code = current.get("weather_code")
    try:
        code_i = int(code) if code is not None else 0
    except (TypeError, ValueError):
        code_i = 0
    return WeatherNow(
        temp_c=temp,
        apparent_c=_num(current.get("apparent_temperature")),
        code=code_i,
        wind_kmh=_num(current.get("wind_speed_10m")),
        today_min=_num(mins[0]) if mins else None,
        today_max=_num(maxs[0]) if maxs else None,
    )


def _parse_env(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        out[key.strip()] = raw.strip().strip('"').strip("'")
    return out


def _point_from_mapping(data: dict) -> tuple[float, float] | None:
    lat = _num(data.get("lat", data.get("DEFAULT_LAT", data.get("DEFAULT_LATITUDE"))))
    lon = _num(data.get("lon", data.get("DEFAULT_LON", data.get("DEFAULT_LONGITUDE"))))
    if lat is None or lon is None:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lat, lon


def _read_config(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_point(
    config_path: Path | None = None,
    env_path: Path | None = None,
) -> tuple[float, float] | None:
    """Сначала weather.json, затем координаты из .env ассистента."""
    cfg = _CONFIG_PATH if config_path is None else config_path
    point = _point_from_mapping(_read_config(cfg))
    if point:
        return point
    env = _parse_env(_ENV_PATH if env_path is None else env_path)
    return _point_from_mapping(env)


def weather_enabled(config_path: Path | None = None) -> bool:
    """Нет ключа — погода включена, как раньше."""
    data = _read_config(_CONFIG_PATH if config_path is None else config_path)
    if "enabled" not in data:
        return True
    return data["enabled"] is True


def set_weather_enabled(enabled: bool, config_path: Path | None = None) -> None:
    """Пишет enabled, не трогая lat/lon, если они уже лежат в файле."""
    path = _CONFIG_PATH if config_path is None else config_path
    data = _read_config(path)
    data["enabled"] = bool(enabled)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        logging.warning("[Погода] Не записал %s: %s", path, exc)


def fetch_now(
    point: tuple[float, float] | None = None,
    timeout: float = 8,
) -> WeatherNow | None:
    if point is None:
        point = load_point()
    if point is None:
        logging.warning("[Погода] Нет координат: weather.json или DEFAULT_LAT/LON.")
        return None
    lat, lon = point
    query = urllib.parse.urlencode(
        {
            "latitude": f"{lat:.6f}",
            "longitude": f"{lon:.6f}",
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min",
            "timezone": "auto",
            "forecast_days": 1,
        }
    )
    request = urllib.request.Request(
        f"https://api.open-meteo.com/v1/forecast?{query}",
        headers={"User-Agent": "gotham-weather"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        logging.warning("[Погода] %s", exc)
        return None
    if not isinstance(payload, dict):
        return None
    return parse_forecast(payload)


def stick_window(widget) -> None:
    """На всех столах, вне дока, слой ниже окон."""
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

        window = int(widget.winId())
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

        desktop = ctypes.c_ulong(0xFFFFFFFF)
        x11.XChangeProperty(
            display,
            window,
            atom(b"_NET_WM_DESKTOP"),
            atom(b"CARDINAL"),
            32,
            0,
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


class WeatherBoard(QWidget):
    """Температура крупно, справа условие и ветер. Тот же слой, что у часов."""

    arrived = Signal(object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Погода")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnBottomHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._now: WeatherNow | None = None
        self._failed = False
        self._enabled = weather_enabled()
        self._drag: QPoint | None = None
        self._press_global: QPoint | None = None
        self._placed = False
        self._dragged_by_user = False
        self.arrived.connect(self._apply)
        self._fit()
        threading.Thread(target=self._loop, name="gotham-weather", daemon=True).start()
        app = QGuiApplication.instance()
        if app is not None:
            app.screenRemoved.connect(self._bring_back)
            app.screenAdded.connect(self._bring_back)

    def _loop(self) -> None:
        while True:
            snap = fetch_now()
            self.arrived.emit(snap)
            time.sleep(_REFRESH_FAIL if snap is None else _REFRESH_OK)

    def _apply(self, snap: WeatherNow | None) -> None:
        if snap is None:
            if self._now is not None:
                return
            self._failed = True
        else:
            self._failed = False
            self._now = snap
        self._fit()
        self.update()
        if self._enabled and not self.isVisible():
            self.show()
            self.lower()

    def set_enabled(self, enabled: bool) -> None:
        """Спрятать или показать плашку. Сеть при этом не останавливается."""
        self._enabled = bool(enabled)
        if not self._enabled:
            self.hide()
            return
        self._fit()
        self.update()
        self.show()
        self.lower()
        QTimer.singleShot(0, self._skip_dock)

    def _fonts(self):
        temp = QFont("Impact")
        temp.setPixelSize(84)
        cond = QFont("GE Inspira")
        cond.setPixelSize(42)
        meta = QFont("Adwaita Sans")
        meta.setPixelSize(20)
        meta.setWeight(QFont.Weight.Light)
        return temp, cond, meta

    def _lines(self) -> tuple[str, str, str, str]:
        if self._now is None:
            detail = "нет сети" if self._failed else ""
            return "—", "", detail, ""
        return (
            temp_text(self._now.temp_c),
            self._now.condition,
            detail_line(self._now),
            range_line(self._now),
        )

    def _fit(self) -> None:
        temp_font, cond_font, meta_font = self._fonts()
        temp, cond, detail, span = self._lines()
        temp_m = QFontMetrics(temp_font)
        cond_m = QFontMetrics(cond_font)
        meta_m = QFontMetrics(meta_font)
        temp_w = temp_m.horizontalAdvance(temp)
        col_w = max(
            cond_m.horizontalAdvance(cond) if cond else 0,
            meta_m.horizontalAdvance(detail) if detail else 0,
            meta_m.horizontalAdvance(span) if span else 0,
        )
        gap = 16 if col_w else 0
        block_h = 0
        if cond:
            block_h += cond_m.height()
        if detail:
            block_h += (4 if block_h else 0) + meta_m.height()
        if span:
            block_h += (2 if block_h else 0) + meta_m.height()
        if block_h == 0 and detail:
            block_h = meta_m.height()
        height = 8 + max(temp_m.height(), block_h) + 8
        width = 12 + temp_w + gap + col_w + 16
        self.resize(max(width, 80), max(height, 48))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        temp_font, cond_font, meta_font = self._fonts()
        temp, cond, detail, span = self._lines()
        temp_m = QFontMetrics(temp_font)
        cond_m = QFontMetrics(cond_font)
        meta_m = QFontMetrics(meta_font)

        block_h = 0
        if cond:
            block_h += cond_m.height()
        if detail:
            block_h += (4 if block_h else 0) + meta_m.height()
        if span:
            block_h += (2 if block_h else 0) + meta_m.height()
        content_h = max(temp_m.height(), block_h)
        temp_top = 8 + max(0, (content_h - temp_m.height()) // 2)
        block_top = 8 + max(0, (content_h - block_h) // 2)

        painter.setFont(temp_font)
        painter.setPen(QColor(_TEMP_COLOR))
        painter.drawText(12, temp_top + temp_m.ascent(), temp)

        text_x = 12 + temp_m.horizontalAdvance(temp) + 16
        y = block_top
        if cond:
            painter.setFont(cond_font)
            painter.setPen(QColor(_ACCENT))
            painter.drawText(text_x, y + cond_m.ascent(), cond)
            y += cond_m.height() + 4
        painter.setFont(meta_font)
        painter.setPen(QColor(_META_COLOR))
        if detail:
            painter.drawText(text_x, y + meta_m.ascent(), detail)
            y += meta_m.height() + 2
        if span:
            painter.drawText(text_x, y + meta_m.ascent(), span)
        painter.end()

    def _clock_anchor(self) -> tuple[int, int] | None:
        path = _DIR / "gotham_qt.pos"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return int(data["x"]), int(data["y"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _default_pos(self) -> tuple[int, int]:
        screens = QGuiApplication.screens()
        clock = self._clock_anchor()
        screen = None
        if clock is not None:
            probe = QPoint(clock[0] + 40, clock[1] + 20)
            for item in screens:
                if item.geometry().contains(probe):
                    screen = item
                    break
        if screen is None and screens:
            screen = max(screens, key=lambda item: item.geometry().y())
        if screen is None:
            return 16, 66
        geo = screen.geometry()
        y = clock[1] if clock is not None else geo.y() + 66
        y = max(geo.y() + 8, min(y, geo.y() + geo.height() - self.height() - 8))
        x = geo.x() + 16
        if clock is not None and x + self.width() + 12 > clock[0]:
            x = min(geo.x() + geo.width() - self.width() - 16, clock[0] + 560)
        return x, y

    def _remembered_pos(self) -> tuple[int, int] | None:
        try:
            data = json.loads(_POS_PATH.read_text(encoding="utf-8"))
            return int(data["x"]), int(data["y"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _pos_on_screen(self, x: int, y: int) -> bool:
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
        try:
            _DIR.mkdir(parents=True, exist_ok=True)
            _POS_PATH.write_text(
                json.dumps({"x": self.x(), "y": self.y()}),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _bring_back(self, *_args) -> None:
        QTimer.singleShot(400, self._ensure_on_screen)

    def _ensure_on_screen(self) -> None:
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
        stick_window(self)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._press_global = event.globalPosition().toPoint()
        self._drag = self._press_global - self.frameGeometry().topLeft()
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() != Qt.MouseButton.LeftButton or self._drag is None:
            return
        self.move(event.globalPosition().toPoint() - self._drag)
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
        if moved:
            self._dragged_by_user = True
            self._save_pos()
            self._skip_dock()
        self._drag = None
        self._press_global = None
        self.lower()
        event.accept()


def _lock() -> None:
    try:
        _DIR.mkdir(parents=True, exist_ok=True)
        handle = open(_LOCK_PATH, "a", encoding="utf-8")
    except OSError:
        sys.exit(1)
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(0)
    globals()["_LOCK_HANDLE"] = handle


def main() -> None:
    _lock()
    app = QApplication(sys.argv)
    board = WeatherBoard()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
