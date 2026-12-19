#!/usr/bin/env python3
import unittest

from gotham_qt import format_time, marquee_offset


class TrackUiTests(unittest.TestCase):
    def test_format_time(self) -> None:
        self.assertEqual(format_time(0), "0:00")
        self.assertEqual(format_time(12.9), "0:12")
        self.assertEqual(format_time(478), "7:58")
        self.assertEqual(format_time(3661), "1:01:01")

    def test_marquee_stays_put_without_overflow(self) -> None:
        self.assertEqual(marquee_offset(3.0, 0), 0.0)

    def test_marquee_waits_then_reaches_the_end(self) -> None:
        overflow = 72.0
        self.assertEqual(marquee_offset(0.2, overflow), 0.0)
        travel = overflow / 36.0
        self.assertAlmostEqual(marquee_offset(1.8 + travel, overflow), overflow)


if __name__ == "__main__":
    unittest.main()
