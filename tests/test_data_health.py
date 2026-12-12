"""Synthetic fixtures: dates are generated relative to today, no user records.

Regression guard for the data_health false alarm: a stale Mi Fitness *source*
store must not fail the health check when a newer sync already delivered fresh
merged wellness into this plugin. Uses an in-memory DB so the test needs no
filesystem writes.
"""
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from indoor_coach import mifitness
from indoor_coach.service import Service


def _days_ago(n):
    return (date.today() - timedelta(days=n)).isoformat()


def _wellness(day):
    return {"date": day, "sleep_hours": 7.5, "hrv_ms": 60.0, "hrv_type": "RMSSD",
            "device": "Synthetic Band"}


class DataHealthFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.svc = Service(":memory:")

    def tearDown(self):
        self.svc.store.close()

    def test_stale_source_with_fresh_merged_wellness_is_healthy(self):
        self.svc.store.put_many("wellness", [_wellness(_days_ago(0))])
        stale = {"newest_sleep_day": _days_ago(5), "age_days": 5}
        with patch.object(mifitness, "freshness", return_value=stale):
            health = self.svc.call("data_health", {})
        self.assertTrue(health["ok"], health["problems"])
        self.assertEqual(health["problems"], [])
        self.assertEqual(health["plugin_wellness_day"], _days_ago(0))
        self.assertEqual(health["plugin_wellness_age_days"], 0)

    def test_stale_source_and_stale_merged_wellness_reports_login(self):
        self.svc.store.put_many("wellness", [_wellness(_days_ago(5))])
        stale = {"newest_sleep_day": _days_ago(5), "age_days": 5}
        with patch.object(mifitness, "freshness", return_value=stale):
            health = self.svc.call("data_health", {})
        self.assertFalse(health["ok"])
        self.assertTrue(any("Mi Fitness sleep is 5 days old" in p for p in health["problems"]))
        self.assertEqual(health["plugin_wellness_age_days"], 5)

    def test_missing_source_data_still_reported(self):
        self.svc.store.put_many("wellness", [_wellness(_days_ago(0))])
        empty = {"newest_sleep_day": None, "age_days": None}
        with patch.object(mifitness, "freshness", return_value=empty):
            health = self.svc.call("data_health", {})
        self.assertFalse(health["ok"])
        self.assertIn("no Mi Fitness sleep data found", health["problems"])


class FieldCoverageTests(unittest.TestCase):
    """A single-source field going quiet must be visible while other fields stay current."""

    def setUp(self):
        self.svc = Service(":memory:")

    def tearDown(self):
        self.svc.store.close()

    def _full(self, day):
        return dict(_wellness(day), resting_hr_bpm=46, bedtime="23:00",
                    deep_sleep_pct=15.0, light_sleep_pct=60.0)

    def test_local_only_fields_flagged_when_only_they_stop(self):
        # Today still has the cloud fields; only the local-only fields stop.
        today = dict(_wellness(_days_ago(0)), deep_sleep_pct=12.0, light_sleep_pct=61.0)
        self.svc.store.put_many("wellness", [self._full(_days_ago(5)), today])
        stale_local = {"newest_sleep_day": _days_ago(5), "age_days": 5}
        with patch.object(mifitness, "freshness", return_value=stale_local):
            health = self.svc.call("data_health", {})
        self.assertTrue(health["ok"], health["problems"])
        self.assertEqual(set(health["one_sided_fields"]), {"resting_hr_bpm"})
        self.assertEqual(health["field_freshness"]["bedtime"]["age_days"], 5)
        self.assertEqual(health["field_freshness"]["resting_hr_bpm"]["age_days"], 5)
        self.assertEqual(health["field_freshness"]["hrv_ms"]["age_days"], 0)
        self.assertEqual(health["field_freshness"]["bedtime"]["sources"], ["local", "cloud"])
        self.assertTrue(any("One-sided source gap" in w for w in health["warnings"]))

    def test_no_gap_when_every_field_is_current(self):
        self.svc.store.put_many("wellness", [self._full(_days_ago(0))])
        current = {"newest_sleep_day": _days_ago(0), "age_days": 0}
        with patch.object(mifitness, "freshness", return_value=current):
            health = self.svc.call("data_health", {})
        self.assertTrue(health["ok"])
        self.assertEqual(health["one_sided_fields"], [])
        self.assertEqual(health["warnings"], [])

    def test_total_outage_is_not_reported_as_one_sided(self):
        self.svc.store.put_many("wellness", [self._full(_days_ago(5))])
        stale = {"newest_sleep_day": _days_ago(5), "age_days": 5}
        with patch.object(mifitness, "freshness", return_value=stale):
            health = self.svc.call("data_health", {})
        self.assertFalse(health["ok"])
        self.assertEqual(health["one_sided_fields"], [])


if __name__ == "__main__":
    unittest.main()
