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
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QApplication, QWidget

_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "gotham-qt"
_POS_PATH = _DIR / "weather_qt.pos"
_CONFIG_PATH = _DIR / "weather.json"
_ENV_PATH = Path.home() / "VoiceAssistant" / ".env"
_LOCK_PATH = _DIR / "weather_qt.lock"
_REFRESH_OK = 15 * 60
_RETRY_DELAYS = (5, 10, 20, 40, 80, 160, 300)
_STALE_TICK = 15
_SLEEP_GAP = 90
_HOUR_SLOTS = 6
_DRAG_SLOP = 4
_ICON = 28
_HOUR_ICON = 22
_TOP_PAD = 16
_CITY_DROP = 30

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
_HOUR_COLOR = "#8A8A8A"


@dataclass(frozen=True)
class HourSlot:
    label: str
    temp_c: float
    code: int
    night: bool
    wind_kmh: float | None = None


@dataclass(frozen=True)
class WeatherNow:
    temp_c: float
    apparent_c: float | None
    code: int
    wind_kmh: float | None
    today_min: float | None
    today_max: float | None
    precip_mm: float | None = None
    precip_prob: float | None = None
    city: str = ""
    night: bool = False
    hours: tuple[HourSlot, ...] = ()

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


def wind_ms(speed_kmh: float | None) -> int | None:
    if speed_kmh is None:
        return None
    return int(float(speed_kmh) / 3.6 + 0.5)


def wind_text(speed_kmh: float | None) -> str:
    speed_ms = wind_ms(speed_kmh)
    if speed_ms is None:
        return ""
    if speed_ms <= 0:
        return "штиль"
    return f"ветер {speed_ms} м/с"


def wind_short(speed_kmh: float | None) -> str:
    speed_ms = wind_ms(speed_kmh)
    if speed_ms is None:
        return ""
    if speed_ms <= 0:
        return "штиль"
    return f"{speed_ms} м/с"


def detail_line(now: WeatherNow) -> str:
    """Ощущается, если заметно отличается от температуры."""
    if now.apparent_c is not None and abs(round(now.apparent_c) - round(now.temp_c)) >= 3:
        return f"ощущается {temp_text(now.apparent_c)}"
    return ""


def range_line(now: WeatherNow) -> str:
    if now.today_min is None or now.today_max is None:
        return ""
    return f"сегодня {temp_text(now.today_min)} … {temp_text(now.today_max)}"


def precip_line(now: WeatherNow) -> str:
    if now.precip_mm is not None and now.precip_mm >= 0.1:
        amount = f"{now.precip_mm:.1f}".replace(".", ",")
        return f"осадки {amount} мм"
    if now.precip_prob is None:
        return ""
    chance = int(round(now.precip_prob))
    if chance <= 0:
        return "без осадков"
    return f"осадки {chance}%"


def retry_delay(fail_count: int) -> int:
    index = min(max(int(fail_count), 0), len(_RETRY_DELAYS) - 1)
    return _RETRY_DELAYS[index]


def is_stale(fetched_at: float, now: float, max_age: float = _REFRESH_OK) -> bool:
    return fetched_at <= 0 or (now - fetched_at) >= max_age


def _num(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_local(text: object) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def local_now(utc_offset: int, now: datetime | None = None) -> datetime:
    if now is not None:
        return now
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=int(utc_offset))


def _sun_bounds(daily: dict, day: datetime) -> tuple[datetime | None, datetime | None]:
    days = daily.get("time") or []
    rises = daily.get("sunrise") or []
    sets = daily.get("sunset") or []
    key = day.strftime("%Y-%m-%d")
    for index, stamp in enumerate(days):
        if stamp != key:
            continue
        rise = _parse_local(rises[index]) if index < len(rises) else None
        sett = _parse_local(sets[index]) if index < len(sets) else None
        return rise, sett
    rise = _parse_local(rises[0]) if rises else None
    sett = _parse_local(sets[0]) if sets else None
    return rise, sett


def is_night_at(moment: datetime, daily: dict) -> bool:
    sunrise, sunset = _sun_bounds(daily, moment)
    if sunrise is None or sunset is None:
        return moment.hour < 7 or moment.hour >= 19
    return moment < sunrise or moment >= sunset


def _hour_slots(data: dict, now: datetime) -> tuple[HourSlot, ...]:
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    temps = hourly.get("temperature_2m") or []
    codes = hourly.get("weather_code") or []
    winds = hourly.get("wind_speed_10m") or []
    daily = data.get("daily") or {}
    slots: list[HourSlot] = []
    for index, stamp in enumerate(times):
        moment = _parse_local(stamp)
        temp = _num(temps[index]) if index < len(temps) else None
        if moment is None or temp is None or moment <= now:
            continue
        code_raw = codes[index] if index < len(codes) else 0
        try:
            code = int(code_raw) if code_raw is not None else 0
        except (TypeError, ValueError):
            code = 0
        slots.append(
            HourSlot(
                label=f"{moment.hour:02d}",
                temp_c=temp,
                code=code,
                night=is_night_at(moment, daily),
                wind_kmh=_num(winds[index]) if index < len(winds) else None,
            )
        )
        if len(slots) >= _HOUR_SLOTS:
            break
    return tuple(slots)


def _precip_prob(data: dict, hours: tuple[HourSlot, ...], now: datetime) -> float | None:
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    probs = hourly.get("precipitation_probability") or []
    upcoming: list[float] = []
    if probs:
        for index, stamp in enumerate(times):
            moment = _parse_local(stamp)
            prob = _num(probs[index]) if index < len(probs) else None
            if moment is None or prob is None or moment <= now:
                continue
            upcoming.append(prob)
            if len(upcoming) >= _HOUR_SLOTS:
                break
        if upcoming:
            return max(upcoming)
    daily = data.get("daily") or {}
    daily_prob = daily.get("precipitation_probability_max") or []
    if daily_prob:
        return _num(daily_prob[0])
    if hours:
        return None
    return None


def parse_forecast(
    data: dict,
    city: str = "",
    now: datetime | None = None,
) -> WeatherNow | None:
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
    offset = data.get("utc_offset_seconds")
    try:
        offset_i = int(offset) if offset is not None else 0
    except (TypeError, ValueError):
        offset_i = 0
    moment = local_now(offset_i, now)
    hours = _hour_slots(data, moment)
    return WeatherNow(
        temp_c=temp,
        apparent_c=_num(current.get("apparent_temperature")),
        code=code_i,
        wind_kmh=_num(current.get("wind_speed_10m")),
        today_min=_num(mins[0]) if mins else None,
        today_max=_num(maxs[0]) if maxs else None,
        precip_mm=_num(current.get("precipitation")),
        precip_prob=_precip_prob(data, hours, moment),
        city=city.strip(),
        night=is_night_at(moment, daily),
        hours=hours,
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


def _pretty_city(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        return ""
    return name[:1].upper() + name[1:]


def _city_from_mapping(data: dict) -> str:
    for key in ("city", "DEFAULT_CITY", "name"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return _pretty_city(value)
    return ""


def _write_config(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        logging.warning("[Погода] Не записал %s: %s", path, exc)


def reverse_city(point: tuple[float, float], timeout: float = 8) -> str:
    lat, lon = point
    query = urllib.parse.urlencode(
        {
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
            "format": "json",
            "accept-language": "ru",
            "zoom": 10,
        }
    )
    request = urllib.request.Request(
        f"https://nominatim.openstreetmap.org/reverse?{query}",
        headers={"User-Agent": "gotham-weather"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        logging.warning("[Погода] Город не определился: %s", exc)
        return ""
    if not isinstance(payload, dict):
        return ""
    address = payload.get("address") if isinstance(payload.get("address"), dict) else {}
    for key in ("city", "town", "village", "municipality", "county", "state"):
        value = address.get(key)
        if isinstance(value, str) and value.strip():
            return _pretty_city(value)
    name = payload.get("name")
    return _pretty_city(name) if isinstance(name, str) else ""


def load_city(
    config_path: Path | None = None,
    env_path: Path | None = None,
    point: tuple[float, float] | None = None,
    lookup: bool = True,
) -> str:
    """Имя места: weather.json, DEFAULT_CITY, затем reverse geocode."""
    cfg_path = _CONFIG_PATH if config_path is None else config_path
    cfg = _read_config(cfg_path)
    city = _city_from_mapping(cfg)
    if city:
        return city
    env = _parse_env(_ENV_PATH if env_path is None else env_path)
    city = _city_from_mapping(env)
    if city:
        return city
    if not lookup:
        return ""
    if point is None:
        point = load_point(cfg_path, env_path)
    if point is None:
        return ""
    city = reverse_city(point)
    if city:
        cfg["city"] = city
        _write_config(cfg_path, cfg)
    return city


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
    _write_config(path, data)


def fetch_forecast(
    point: tuple[float, float] | None = None,
    timeout: float = 8,
) -> dict | None:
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
            "current": (
                "temperature_2m,apparent_temperature,weather_code,"
                "wind_speed_10m,precipitation"
            ),
            "hourly": (
                "temperature_2m,weather_code,precipitation,"
                "precipitation_probability,wind_speed_10m"
            ),
            "daily": (
                "temperature_2m_max,temperature_2m_min,sunrise,sunset,"
                "precipitation_probability_max"
            ),
            "timezone": "auto",
            "forecast_days": 2,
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
    return payload


def fetch_now(
    point: tuple[float, float] | None = None,
    timeout: float = 8,
) -> WeatherNow | None:
    payload = fetch_forecast(point, timeout)
    if payload is None:
        return None
    city = load_city(point=point)
    return parse_forecast(payload, city=city)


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


def _paint_icon(
    painter: QPainter,
    code: int,
    night: bool,
    x: int,
    y: int,
    size: int,
) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    cx = x + size / 2
    cy = y + size / 2
    if code in (0, 1, 2):
        if night:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(_TEMP_COLOR))
            moon = QPainterPath()
            moon.addEllipse(cx - size * 0.28, cy - size * 0.30, size * 0.56, size * 0.56)
            cut = QPainterPath()
            cut.addEllipse(cx - size * 0.10, cy - size * 0.34, size * 0.52, size * 0.52)
            painter.drawPath(moon.subtracted(cut))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(_ACCENT))
            painter.drawEllipse(QPoint(int(cx), int(cy - size * 0.04)), int(size * 0.22), int(size * 0.22))
            painter.setPen(QPen(QColor(_ACCENT), max(1.2, size * 0.06)))
            for angle in range(0, 360, 45):
                painter.save()
                painter.translate(cx, cy - size * 0.04)
                painter.rotate(angle)
                painter.drawLine(0, int(-size * 0.32), 0, int(-size * 0.42))
                painter.restore()
        if code in (1, 2):
            _paint_cloud(painter, x, y + size * 0.28, size, QColor(_META_COLOR))
    elif code in (3,):
        _paint_cloud(painter, x, y + size * 0.18, size, QColor(_META_COLOR))
    elif code in (45, 48):
        painter.setPen(QPen(QColor(_META_COLOR), max(1.2, size * 0.08)))
        for i, yy in enumerate((0.32, 0.50, 0.68)):
            inset = size * (0.18 if i != 1 else 0.10)
            painter.drawLine(int(x + inset), int(y + size * yy), int(x + size - inset), int(y + size * yy))
    elif code >= 95:
        _paint_cloud(painter, x, y + size * 0.08, size, QColor(_META_COLOR))
        bolt = QPainterPath()
        bolt.moveTo(cx + size * 0.04, y + size * 0.48)
        bolt.lineTo(cx - size * 0.10, y + size * 0.70)
        bolt.lineTo(cx + size * 0.02, y + size * 0.70)
        bolt.lineTo(cx - size * 0.06, y + size * 0.92)
        bolt.lineTo(cx + size * 0.16, y + size * 0.62)
        bolt.lineTo(cx + size * 0.04, y + size * 0.62)
        bolt.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(_ACCENT))
        painter.drawPath(bolt)
    elif code >= 71:
        _paint_cloud(painter, x, y + size * 0.08, size, QColor(_META_COLOR))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(_TEMP_COLOR))
        for dx in (-0.16, 0.0, 0.16):
            painter.drawEllipse(
                QPoint(int(cx + size * dx), int(y + size * 0.78)),
                max(1, int(size * 0.06)),
                max(1, int(size * 0.06)),
            )
    else:
        _paint_cloud(painter, x, y + size * 0.08, size, QColor(_META_COLOR))
        painter.setPen(QPen(QColor(_META_COLOR), max(1.2, size * 0.07)))
        for dx in (-0.16, 0.0, 0.16):
            painter.drawLine(
                int(cx + size * dx),
                int(y + size * 0.68),
                int(cx + size * dx - size * 0.04),
                int(y + size * 0.88),
            )
    painter.restore()


def _paint_cloud(painter: QPainter, x: float, y: float, size: float, color: QColor) -> None:
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(QRect(int(x + size * 0.18), int(y + size * 0.22), int(size * 0.34), int(size * 0.28)))
    painter.drawEllipse(QRect(int(x + size * 0.40), int(y + size * 0.12), int(size * 0.38), int(size * 0.34)))
    painter.drawRoundedRect(
        QRect(int(x + size * 0.16), int(y + size * 0.32), int(size * 0.68), int(size * 0.28)),
        size * 0.12,
        size * 0.12,
    )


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
        self._payload: dict | None = None
        self._city = ""
        self._fetched_at = 0.0
        self._failed = False
        self._enabled = weather_enabled()
        self._drag: QPoint | None = None
        self._press_global: QPoint | None = None
        self._placed = False
        self._dragged_by_user = False
        self._wake = threading.Event()
        self._last_wall = time.time()
        self.arrived.connect(self._apply)
        self._fit()
        threading.Thread(target=self._loop, name="gotham-weather", daemon=True).start()
        self._watch = QTimer(self)
        self._watch.timeout.connect(self._on_watch)
        self._watch.start(_STALE_TICK * 1000)
        app = QGuiApplication.instance()
        if app is not None:
            app.screenRemoved.connect(self._bring_back)
            app.screenAdded.connect(self._bring_back)
            app.applicationStateChanged.connect(self._on_app_state)

    def _loop(self) -> None:
        fails = 0
        while True:
            point = load_point()
            payload = fetch_forecast(point)
            city = self._city or load_city(point=point)
            self.arrived.emit((payload, city))
            if payload is None:
                delay = retry_delay(fails)
                fails += 1
            else:
                fails = 0
                delay = _REFRESH_OK
            self._wake.wait(delay)
            self._wake.clear()

    def _request_refresh(self) -> None:
        self._wake.set()

    def _on_watch(self) -> None:
        now = time.time()
        slept = (now - self._last_wall) >= _SLEEP_GAP
        self._last_wall = now
        if slept or is_stale(self._fetched_at, now):
            self._request_refresh()
            return
        if self._payload is not None:
            self._rebuild_from_cache()

    def _on_app_state(self, *_args) -> None:
        self._on_watch()

    def _rebuild_from_cache(self) -> None:
        if self._payload is None:
            return
        snap = parse_forecast(self._payload, city=self._city)
        if snap is None:
            return
        self._now = snap
        self._fit()
        self.update()

    def _apply(self, item: object) -> None:
        payload, city = item if isinstance(item, tuple) else (item, self._city)
        if isinstance(city, str) and city:
            self._city = city
        if not isinstance(payload, dict):
            if self._now is None:
                self._failed = True
                self._fit()
                self.update()
            return
        snap = parse_forecast(payload, city=self._city)
        if snap is None:
            if self._now is None:
                self._failed = True
                self._fit()
                self.update()
            return
        self._failed = False
        self._payload = payload
        self._fetched_at = time.time()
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
        hour = QFont("Adwaita Sans")
        hour.setPixelSize(18)
        hour.setWeight(QFont.Weight.Light)
        city = QFont("Adwaita Sans")
        city.setPixelSize(20)
        city.setWeight(QFont.Weight.Light)
        return temp, cond, meta, hour, city

    def _lines(self) -> tuple[str, str, str, str, str, str, str]:
        if self._now is None:
            detail = "нет сети" if self._failed else ""
            return "—", "", detail, "", "", "", ""
        return (
            temp_text(self._now.temp_c),
            self._now.condition,
            detail_line(self._now),
            wind_text(self._now.wind_kmh),
            range_line(self._now),
            precip_line(self._now),
            self._now.city,
        )

    def _fit(self) -> None:
        temp_font, cond_font, meta_font, hour_font, city_font = self._fonts()
        temp, cond, detail, wind, span, precip, city = self._lines()
        temp_m = QFontMetrics(temp_font)
        cond_m = QFontMetrics(cond_font)
        meta_m = QFontMetrics(meta_font)
        hour_m = QFontMetrics(hour_font)
        city_m = QFontMetrics(city_font)
        temp_w = temp_m.horizontalAdvance(temp)
        icon_w = (_ICON + 8) if cond else 0
        col_w = max(
            cond_m.horizontalAdvance(cond) + icon_w if cond else 0,
            meta_m.horizontalAdvance(detail) if detail else 0,
            meta_m.horizontalAdvance(wind) if wind else 0,
            meta_m.horizontalAdvance(span) if span else 0,
            meta_m.horizontalAdvance(precip) if precip else 0,
        )
        gap = 16 if col_w else 0
        block_h = 0
        if cond:
            block_h += max(cond_m.height(), _ICON)
        if detail:
            block_h += (4 if block_h else 0) + meta_m.height()
        if wind:
            block_h += (2 if block_h else 0) + meta_m.height()
        if span:
            block_h += (2 if block_h else 0) + meta_m.height()
        if precip:
            block_h += (2 if block_h else 0) + meta_m.height()
        if block_h == 0 and (detail or wind):
            block_h = meta_m.height()
        city_h = city_m.height() + 4 if city else 0
        hours = self._now.hours if self._now is not None else ()
        hour_col = 0
        if hours:
            hour_col = max(
                hour_m.horizontalAdvance("00"),
                hour_m.horizontalAdvance("-00°"),
                hour_m.horizontalAdvance("00 м/с"),
                _HOUR_ICON,
            ) + 12
        hours_w = hour_col * len(hours)
        hours_h = (hour_m.height() * 3 + _HOUR_ICON + 14) if hours else 0
        height = _TOP_PAD + city_h + max(temp_m.height(), block_h) + (8 if hours else 0) + hours_h + 8
        width = 12 + max(temp_w + gap + col_w, city_m.horizontalAdvance(city) if city else 0, hours_w) + 16
        self.resize(max(width, 80), max(height, 48))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        temp_font, cond_font, meta_font, hour_font, city_font = self._fonts()
        temp, cond, detail, wind, span, precip, city = self._lines()
        temp_m = QFontMetrics(temp_font)
        cond_m = QFontMetrics(cond_font)
        meta_m = QFontMetrics(meta_font)
        hour_m = QFontMetrics(hour_font)
        city_m = QFontMetrics(city_font)

        y = _TOP_PAD
        if city:
            painter.setFont(city_font)
            painter.setPen(QColor(_META_COLOR))
            painter.drawText(12, y + _CITY_DROP + city_m.ascent(), city)
            y += city_m.height() + 4
        block_h = 0
        if cond:
            block_h += max(cond_m.height(), _ICON)
        if detail:
            block_h += (4 if block_h else 0) + meta_m.height()
        if wind:
            block_h += (2 if block_h else 0) + meta_m.height()
        if span:
            block_h += (2 if block_h else 0) + meta_m.height()
        if precip:
            block_h += (2 if block_h else 0) + meta_m.height()
        content_h = max(temp_m.height(), block_h)
        temp_top = y + max(0, (content_h - temp_m.height()) // 2)
        block_top = y + max(0, (content_h - block_h) // 2)

        painter.setFont(temp_font)
        painter.setPen(QColor(_TEMP_COLOR))
        painter.drawText(12, temp_top + temp_m.ascent(), temp)

        text_x = 12 + temp_m.horizontalAdvance(temp) + 16
        row_y = block_top
        if cond:
            icon_y = row_y + max(0, (max(cond_m.height(), _ICON) - _ICON) // 2)
            night = bool(self._now.night) if self._now is not None else False
            code = int(self._now.code) if self._now is not None else 3
            _paint_icon(painter, code, night, text_x, icon_y, _ICON)
            painter.setFont(cond_font)
            painter.setPen(QColor(_ACCENT))
            cond_y = row_y + max(0, (_ICON - cond_m.height()) // 2)
            painter.drawText(text_x + _ICON + 8, cond_y + cond_m.ascent(), cond)
            row_y += max(cond_m.height(), _ICON) + 4
        painter.setFont(meta_font)
        painter.setPen(QColor(_META_COLOR))
        if detail:
            painter.drawText(text_x, row_y + meta_m.ascent(), detail)
            row_y += meta_m.height() + 2
        if wind:
            painter.drawText(text_x, row_y + meta_m.ascent(), wind)
            row_y += meta_m.height() + 2
        if span:
            painter.drawText(text_x, row_y + meta_m.ascent(), span)
            row_y += meta_m.height() + 2
        if precip:
            painter.drawText(text_x, row_y + meta_m.ascent(), precip)

        hours = self._now.hours if self._now is not None else ()
        if hours:
            hour_col = max(
                hour_m.horizontalAdvance("00"),
                hour_m.horizontalAdvance("-00°"),
                hour_m.horizontalAdvance("00 м/с"),
                _HOUR_ICON,
            ) + 12
            hours_top = y + content_h + 8
            painter.setFont(hour_font)
            for index, slot in enumerate(hours):
                col_x = 12 + index * hour_col
                painter.setPen(QColor(_HOUR_COLOR))
                label_w = hour_m.horizontalAdvance(slot.label)
                painter.drawText(
                    col_x + (hour_col - 12 - label_w) // 2,
                    hours_top + hour_m.ascent(),
                    slot.label,
                )
                icon_x = col_x + (hour_col - 12 - _HOUR_ICON) // 2
                _paint_icon(
                    painter,
                    slot.code,
                    slot.night,
                    icon_x,
                    hours_top + hour_m.height() + 2,
                    _HOUR_ICON,
                )
                temp_label = temp_text(slot.temp_c)
                temp_w = hour_m.horizontalAdvance(temp_label)
                painter.setPen(QColor(_META_COLOR))
                temp_top = hours_top + hour_m.height() + _HOUR_ICON + 6
                painter.drawText(
                    col_x + (hour_col - 12 - temp_w) // 2,
                    temp_top + hour_m.ascent(),
                    temp_label,
                )
                wind_label = wind_short(slot.wind_kmh)
                if wind_label:
                    wind_w = hour_m.horizontalAdvance(wind_label)
                    painter.setPen(QColor(_HOUR_COLOR))
                    painter.drawText(
                        col_x + (hour_col - 12 - wind_w) // 2,
                        temp_top + hour_m.height() + 2 + hour_m.ascent(),
                        wind_label,
                    )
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
