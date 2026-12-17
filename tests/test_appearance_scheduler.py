import os
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from appearance_scheduler import calculate


class AppearanceSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.original_tz = os.environ.get("TZ")

    def tearDown(self):
        if self.original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.original_tz
        time.tzset()

    def calculate_at(self, zone, instant, latitude, longitude):
        os.environ["TZ"] = zone
        time.tzset()
        now = datetime.fromisoformat(instant.replace("Z", "+00:00"))
        status = calculate(latitude, longitude, "fixture", True, now=now)
        return status, now

    def assert_local_events(self, status, day, offset):
        sunrise = datetime.fromisoformat(status["sunrise"])
        sunset = datetime.fromisoformat(status["sunset"])
        self.assertEqual(day, sunrise.date())
        self.assertEqual(day, sunset.date())
        self.assertEqual(offset, sunrise.strftime("%z"))
        self.assertLess(sunrise, sunset)

    def assert_future_event(self, status, now):
        next_event = datetime.fromisoformat(status["next_event"])
        self.assertGreater(next_event.astimezone(timezone.utc), now)

    def test_tokyo_noon_and_nighttime_events_use_the_local_calendar_day(self):
        status, now = self.calculate_at("Asia/Tokyo", "2026-10-04T03:00:00Z", 35.68, 139.69)
        self.assertEqual(("day", "light"), (status["phase"], status["desired_mode"]))
        self.assert_local_events(status, datetime(2026, 10, 4).date(), "+0900")
        self.assertEqual("2026-10-04T05:37+09:00", status["sunrise"])
        self.assertEqual("2026-10-04T17:21+09:00", status["sunset"])
        self.assert_future_event(status, now)

        before_sunrise, before_now = self.calculate_at(
            "Asia/Tokyo", "2026-10-03T19:00:00Z", 35.68, 139.69
        )
        self.assertEqual(("night", "dark"), (before_sunrise["phase"], before_sunrise["desired_mode"]))
        self.assertEqual("2026-10-04T05:37+09:00", before_sunrise["next_event"])
        self.assert_future_event(before_sunrise, before_now)

        after_sunset, after_now = self.calculate_at(
            "Asia/Tokyo", "2026-10-04T09:00:00Z", 35.68, 139.69
        )
        self.assertEqual(("night", "dark"), (after_sunset["phase"], after_sunset["desired_mode"]))
        self.assertEqual("2026-10-05T05:38+09:00", after_sunset["next_event"])
        self.assert_future_event(after_sunset, after_now)

    def test_los_angeles_events_stay_on_the_local_day_before_and_after_sunrise(self):
        noon, now = self.calculate_at("America/Los_Angeles", "2026-10-04T19:00:00Z", 34.05, -118.24)
        self.assertEqual(("day", "light"), (noon["phase"], noon["desired_mode"]))
        self.assert_local_events(noon, datetime(2026, 10, 4).date(), "-0700")
        self.assert_future_event(noon, now)

        before_sunrise, before_now = self.calculate_at(
            "America/Los_Angeles", "2026-10-04T13:00:00Z", 34.05, -118.24
        )
        self.assertEqual("night", before_sunrise["phase"])
        self.assertEqual(datetime(2026, 10, 4).date(), datetime.fromisoformat(before_sunrise["sunrise"]).date())
        self.assert_future_event(before_sunrise, before_now)

        after_sunset, after_now = self.calculate_at(
            "America/Los_Angeles", "2026-10-05T03:00:00Z", 34.05, -118.24
        )
        self.assertEqual("night", after_sunset["phase"])
        self.assertEqual(datetime(2026, 10, 5).date(), datetime.fromisoformat(after_sunset["next_event"]).date())
        self.assert_future_event(after_sunset, after_now)

    def test_berlin_and_dst_boundary_keep_local_event_order_and_zone_rules(self):
        berlin, now = self.calculate_at("Europe/Berlin", "2026-10-04T10:00:00Z", 52.52, 13.405)
        self.assertEqual("day", berlin["phase"])
        self.assert_local_events(berlin, datetime(2026, 10, 4).date(), "+0200")
        self.assert_future_event(berlin, now)

        dst_day, dst_now = self.calculate_at("Europe/Berlin", "2026-03-29T10:00:00Z", 52.52, 13.405)
        self.assertEqual("day", dst_day["phase"])
        self.assert_local_events(dst_day, datetime(2026, 3, 29).date(), "+0200")
        self.assert_future_event(dst_day, dst_now)

    def test_polar_day_and_night_behavior_is_preserved(self):
        polar_day, _ = self.calculate_at("UTC", "2026-06-21T12:00:00Z", 89.0, 0.0)
        self.assertEqual(("polar-day", "light", None), (
            polar_day["phase"], polar_day["desired_mode"], polar_day["next_event"]
        ))
        polar_night, _ = self.calculate_at("UTC", "2026-12-21T12:00:00Z", 89.0, 0.0)
        self.assertEqual(("polar-night", "dark", None), (
            polar_night["phase"], polar_night["desired_mode"], polar_night["next_event"]
        ))


if __name__ == "__main__":
    unittest.main()
