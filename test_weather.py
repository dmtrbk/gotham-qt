# Формат плашки и разбор ответа Open-Meteo. Сеть не нужна.

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import weather_qt


class TestWeatherFormat(unittest.TestCase):
    def test_temp_sign(self):
        self.assertEqual(weather_qt.temp_text(2.4), "+2°")
        self.assertEqual(weather_qt.temp_text(-2.6), "-3°")
        self.assertEqual(weather_qt.temp_text(0.2), "0°")
        self.assertEqual(weather_qt.temp_text(None), "—")

    def test_wind_rounds_half_up(self):
        self.assertEqual(weather_qt.wind_text(14.4), "ветер 4 м/с")
        self.assertEqual(weather_qt.wind_text(1.0), "штиль")
        self.assertEqual(weather_qt.wind_text(None), "")

    def test_parse_and_lines(self):
        now = weather_qt.parse_forecast(
            {
                "current": {
                    "temperature_2m": -2.4,
                    "apparent_temperature": -6.8,
                    "weather_code": 3,
                    "wind_speed_10m": 14.4,
                },
                "daily": {
                    "temperature_2m_min": [-5.2],
                    "temperature_2m_max": [1.1],
                },
            }
        )
        self.assertIsNotNone(now)
        assert now is not None
        self.assertEqual(now.condition, "Пасмурно")
        self.assertEqual(weather_qt.temp_text(now.temp_c), "-2°")
        self.assertEqual(weather_qt.detail_line(now), "ощущается -7°")
        self.assertEqual(weather_qt.wind_text(now.wind_kmh), "ветер 4 м/с")
        self.assertEqual(weather_qt.range_line(now), "сегодня -5° … +1°")

    def test_close_feel_skips_apparent(self):
        now = weather_qt.WeatherNow(8.2, 9.0, 0, 7.2, 4.0, 11.0)
        self.assertEqual(now.condition, "Ясно")
        self.assertEqual(weather_qt.detail_line(now), "")
        self.assertEqual(weather_qt.wind_text(now.wind_kmh), "ветер 2 м/с")

    def test_unknown_code_and_empty_payload(self):
        now = weather_qt.parse_forecast({"current": {"temperature_2m": 1, "weather_code": 123}})
        self.assertIsNotNone(now)
        assert now is not None
        self.assertEqual(now.condition, "Облачно")
        self.assertIsNone(weather_qt.parse_forecast({}))
        self.assertIsNone(weather_qt.parse_forecast({"current": {}}))

    def test_hourly_night_and_precip(self):
        now = weather_qt.parse_forecast(
            {
                "utc_offset_seconds": 18000,
                "current": {
                    "temperature_2m": -7.8,
                    "weather_code": 3,
                    "precipitation": 0.0,
                },
                "hourly": {
                    "time": [
                        "2026-12-19T18:00",
                        "2026-12-19T19:00",
                        "2026-12-19T20:00",
                        "2026-12-19T21:00",
                    ],
                    "temperature_2m": [-8.0, -9.2, -10.1, -11.0],
                    "weather_code": [3, 3, 45, 45],
                    "precipitation_probability": [4, 10, 20, 8],
                    "wind_speed_10m": [23.2, 21.0, 21.6, 22.0],
                },
                "daily": {
                    "time": ["2026-12-19"],
                    "temperature_2m_min": [-22.0],
                    "temperature_2m_max": [-5.8],
                    "sunrise": ["2026-12-19T07:38"],
                    "sunset": ["2026-12-19T16:27"],
                    "precipitation_probability_max": [4],
                },
            },
            city="на сапуне",
            now=weather_qt.datetime(2026, 12, 19, 18, 30),
        )
        self.assertIsNotNone(now)
        assert now is not None
        self.assertTrue(now.night)
        self.assertEqual(now.city, "на сапуне")
        self.assertEqual([slot.label for slot in now.hours], ["19", "20", "21"])
        self.assertTrue(all(slot.night for slot in now.hours))
        self.assertEqual(weather_qt.wind_short(now.hours[0].wind_kmh), "6 м/с")
        self.assertEqual(weather_qt.precip_line(now), "осадки 20%")
        day = weather_qt.parse_forecast(
            {
                "current": {"temperature_2m": 1, "weather_code": 0, "precipitation": 0.4},
                "daily": {
                    "time": ["2026-12-19"],
                    "sunrise": ["2026-12-19T07:38"],
                    "sunset": ["2026-12-19T16:27"],
                },
            },
            now=weather_qt.datetime(2026, 12, 19, 12, 0),
        )
        self.assertIsNotNone(day)
        assert day is not None
        self.assertFalse(day.night)
        self.assertEqual(weather_qt.precip_line(day), "осадки 0,4 мм")

    def test_retry_and_stale(self):
        self.assertEqual(weather_qt.retry_delay(0), 5)
        self.assertEqual(weather_qt.retry_delay(1), 10)
        self.assertEqual(weather_qt.retry_delay(99), 300)
        self.assertTrue(weather_qt.is_stale(0, 100))
        self.assertFalse(weather_qt.is_stale(100, 100 + 60))
        self.assertTrue(weather_qt.is_stale(100, 100 + 15 * 60))

    def test_city_prefers_config_then_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "weather.json"
            env = root / ".env"
            env.write_text("DEFAULT_CITY=на сапуне\n", encoding="utf-8")
            self.assertEqual(
                weather_qt.load_city(cfg, env, lookup=False),
                "На сапуне",
            )
            cfg.write_text(json.dumps({"city": "степь"}), encoding="utf-8")
            self.assertEqual(
                weather_qt.load_city(cfg, env, lookup=False),
                "Степь",
            )

    def test_point_json_beats_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "weather.json"
            env = root / ".env"
            cfg.write_text(json.dumps({"lat": 10, "lon": 20}), encoding="utf-8")
            env.write_text("DEFAULT_LAT=1\nDEFAULT_LON=2\n", encoding="utf-8")
            self.assertEqual(weather_qt.load_point(cfg, env), (10.0, 20.0))
            cfg.write_text("{", encoding="utf-8")
            self.assertEqual(weather_qt.load_point(cfg, env), (1.0, 2.0))
            env.write_text("DEFAULT_LAT=99\nDEFAULT_LON=10\n", encoding="utf-8")
            self.assertIsNone(weather_qt.load_point(cfg, env))

    def test_enabled_keeps_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "weather.json"
            cfg.write_text(json.dumps({"lat": 10, "lon": 20}), encoding="utf-8")
            self.assertTrue(weather_qt.weather_enabled(cfg))
            weather_qt.set_weather_enabled(False, cfg)
            self.assertFalse(weather_qt.weather_enabled(cfg))
            self.assertEqual(
                weather_qt.load_point(cfg, Path(tmp) / "missing.env"),
                (10.0, 20.0),
            )
            weather_qt.set_weather_enabled(True, cfg)
            self.assertTrue(weather_qt.weather_enabled(cfg))
            missing = Path(tmp) / "nope.json"
            self.assertTrue(weather_qt.weather_enabled(missing))


class TestWeatherMenu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_menu_toggles_without_initial_signal(self):
        import gotham_qt

        seen: list[bool] = []
        menu = gotham_qt.build_weather_menu(True, seen.append)
        action = menu.actions()[0]
        self.assertEqual(action.text(), "Погода")
        self.assertTrue(action.isChecked())
        self.assertEqual(seen, [])
        action.setChecked(False)
        self.assertEqual(seen, [False])


if __name__ == "__main__":
    unittest.main()
