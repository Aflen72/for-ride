"""Synthetic fixtures: W/kg comes from the platform weight, never from a guess."""
import unittest

from indoor_coach.service import Service
from indoor_coach.store import validate


class AthleteWeightTests(unittest.TestCase):
    def setUp(self):
        self.svc = Service(":memory:")

    def tearDown(self):
        self.svc.store.close()

    def test_missing_weight_is_reported_not_assumed(self):
        block = self.svc._power_to_weight(192)
        self.assertEqual(block["status"], "missing_weight")
        self.assertIn("Intervals.icu", block["hint"])
        self.assertNotIn("wkg", block)

    def test_wkg_and_target_gap(self):
        self.svc.store.put_many("athlete", [{"id": "current", "weight_kg": 66.0,
                                             "observed_at": "2040-01-01T00:00:00+00:00"}])
        block = self.svc._power_to_weight(192, {"target_wkg": 3.5})
        self.assertEqual(block["status"], "ok")
        self.assertEqual(block["weight_kg"], 66.0)
        self.assertAlmostEqual(block["wkg"], 2.91, places=2)
        self.assertEqual(block["target"]["ftp_w"], 231.0)
        self.assertEqual(block["target"]["gap_w"], 39.0)
        self.assertAlmostEqual(block["target"]["gap_pct"], 20.3, places=1)

    def test_target_without_goal_omits_the_gap(self):
        self.svc.store.put_many("athlete", [{"id": "current", "weight_kg": 70.0}])
        block = self.svc._power_to_weight(200)
        self.assertEqual(block["status"], "ok")
        self.assertNotIn("target", block)

    def test_missing_ftp_keeps_the_weight(self):
        self.svc.store.put_many("athlete", [{"id": "current", "weight_kg": 66.0}])
        block = self.svc._power_to_weight(None)
        self.assertEqual(block["status"], "missing_ftp")
        self.assertEqual(block["weight_kg"], 66.0)

    def test_bad_weight_is_rejected(self):
        with self.assertRaises(ValueError):
            validate({"id": "current", "weight_kg": 5}, "athlete")
        validate({"id": "current", "weight_kg": 66.0}, "athlete")


class GoalTargetTests(unittest.TestCase):
    def setUp(self):
        self.svc = Service(":memory:")

    def tearDown(self):
        self.svc.store.close()

    def test_target_wkg_is_stored(self):
        result = self.svc.call("set_goal", {"goal": {"type": "ftp", "target_date": "2040-06-01",
                                                     "weekly_hours": 5.5, "target_wkg": 3.5}})
        self.assertEqual(result["goal"]["target_wkg"], 3.5)

    def test_target_wkg_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self.svc.call("set_goal", {"goal": {"type": "ftp", "target_wkg": 99}})

    def test_unknown_goal_field_is_rejected(self):
        with self.assertRaises(ValueError):
            self.svc.call("set_goal", {"goal": {"type": "ftp", "weight": 70}})


if __name__ == "__main__":
    unittest.main()
