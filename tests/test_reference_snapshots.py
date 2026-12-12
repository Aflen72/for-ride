"""Synthetic regressions for source snapshots hidden by merged-value priority."""
from copy import deepcopy
from datetime import date, timedelta
import unittest

from indoor_coach.analysis import analyze
from indoor_coach.service import Service

DAY = date(2040, 7, 15)


def day(age=0):
    return (DAY-timedelta(days=age)).isoformat()


def cloud(age=0, **updates):
    return {"date": day(age), "sleep_hours": 7.5, "hrv_ms": 60,
            "hrv_type": "OVERNIGHT_V1", "device": "band-a", "bedtime": "23:50",
            "deep_sleep_pct": 25, "light_sleep_pct": 50, **updates}


class SnapshotReferenceTests(unittest.TestCase):
    def setUp(self):
        self.s = Service(":memory:")
        self.addCleanup(self.s.store.close)
        self.s.store.save_wellness([cloud(i) for i in range(1, 8)], "mifitness_cloud")
        self.s.store.save_wellness([{"date": day(i), "resting_hr_bpm": 50, "device": "ring-b"}
                                   for i in range(1, 8)], "mifitness_local")
        self.s.call("import_wellness", {"records": [
            {"date": day(i), "sleep_hours": 4, "hrv_ms": 10, "hrv_type": "RMSSD",
             "device": "manual-label", "resting_hr_bpm": 90, "bedtime": "14:00",
             "deep_sleep_pct": 10, "light_sleep_pct": 70} for i in range(1, 8)]})
        self.s.store.save_wellness([cloud(sleep_hours=7.2, hrv_ms=64, bedtime="00:10")], "mifitness_cloud")
        self.s.store.save_wellness([{"date": day(), "resting_hr_bpm": 59, "device": "ring-b"}], "mifitness_local")

    def analysis(self, **args):
        return self.s.call("analyze", {"as_of": day(), "ftp": 200, **args})

    def add_training(self):
        self.s.call("import_activities", {"records": [
            {"id": f"synthetic-{i}", "date": day(i), "source": "UPLOAD", "sport": "VirtualRide",
             "indoor": True, "duration_s": 5400, "normalized_power_w": 168 if i in (5,12) else 130}
            for i in (2,5,9,12)]})
        self.s.call("set_goal", {"goal": {"type": "general", "weekly_hours": 4, "weekly_sessions": 3}})

    def test_hidden_snapshots_recover_all_metrics_without_mutating_merged_history(self):
        before_records = deepcopy(self.s.store.records("wellness"))
        before_sources = self.s.store.db.execute("SELECT * FROM wellness_sources ORDER BY day,source").fetchall()
        result = self.analysis()
        expected = {"sleep_hours": (7.5, "mifitness_cloud", "band-a"),
                    "hrv_ms": (60, "mifitness_cloud", "band-a"),
                    "resting_hr_bpm": (50, "mifitness_local", "ring-b"),
                    "deep_sleep_pct": (25, "mifitness_cloud", "band-a"),
                    "light_sleep_pct": (50, "mifitness_cloud", "band-a"),
                    "bedtime": ("23:50", "mifitness_cloud", "band-a")}
        for key, (mean, source, device) in expected.items():
            with self.subTest(metric=key):
                ref = result["dimensions"][key]["reference"]
                self.assertEqual(ref["mean"], mean)
                self.assertEqual(ref["sample_count"], 7)
                self.assertEqual(ref["history_sample_count"], 7)
                self.assertEqual(ref["sample_dates"], sorted(day(i) for i in range(1,8)))
                self.assertEqual(ref["series"]["source"], source)
                self.assertEqual(ref["series"]["device"], device)
                self.assertEqual(ref["selection_basis"], "matched_source_snapshots")
        self.assertEqual(result["dimensions"]["resting_hr_bpm"]["current"], 59)
        self.assertEqual(result["dimensions"]["resting_hr_bpm"]["delta"], 9)
        self.assertIn("resting_hr_bpm", result["caution_flags"])
        self.assertEqual(before_records, self.s.store.records("wellness"))
        self.assertEqual(before_sources, self.s.store.db.execute("SELECT * FROM wellness_sources ORDER BY day,source").fetchall())
        self.assertFalse(any(i["code"].endswith("_reference_unavailable") for i in result["data_review"]["issues"]))

    def test_current_manual_override_keeps_its_own_history_and_priority(self):
        self.s.call("import_wellness", {"records": [
            {"date": day(), "resting_hr_bpm": 80, "device": "manual-label"}]})
        result = self.analysis()
        rhr = result["dimensions"]["resting_hr_bpm"]
        self.assertEqual(rhr["current"], 80)
        self.assertEqual(rhr["reference"]["mean"], 90)
        self.assertEqual(rhr["reference"]["series"]["source"], "manual")
        # Merged device follows the HRV group; RHR must use its own snapshot identity.
        self.assertEqual(result["dimensions"]["hrv_ms"]["reference"]["series"]["device"], "band-a")
        self.assertEqual(rhr["reference"]["series"]["device"], "manual-label")
        self.assertEqual(result["dimensions"]["hrv_ms"]["reference"]["mean"], 60)

    def test_provider_device_and_hrv_type_are_not_pooled(self):
        self.s.store.save_wellness([cloud(4, hrv_ms=None, sleep_hours=None)], "mifitness_cloud")
        self.s.store.save_wellness([cloud(4, hrv_ms=600, sleep_hours=15)], "icu")
        self.s.store.save_wellness([cloud(5, device="other-band", hrv_ms=600, sleep_hours=15)], "mifitness_cloud")
        self.s.store.save_wellness([cloud(6, hrv_type="OTHER_TYPE", hrv_ms=600)], "mifitness_cloud")
        self.s.store.save_wellness([cloud(7, device=None, hrv_ms=600, sleep_hours=15)], "mifitness_cloud")
        result = self.analysis()
        hrv = result["dimensions"]["hrv_ms"]["reference"]
        self.assertEqual(hrv["sample_count"], 3)
        self.assertEqual(hrv["mean"], 60)
        self.assertEqual(hrv["sample_dates"], sorted(day(i) for i in (1,2,3)))
        self.assertEqual(result["dimensions"]["sleep_hours"]["reference"]["sample_count"], 4)
        self.assertEqual(result["dimensions"]["resting_hr_bpm"]["reference"]["sample_count"], 7)

    def test_window_boundaries_deduplication_and_extra_sources(self):
        self.s.store.save_wellness([cloud(8, hrv_ms=900), cloud(-1, hrv_ms=900)], "mifitness_cloud")
        self.s.store.save_wellness([cloud(i, hrv_ms=900) for i in range(1,8)], "icu")
        self.s.store.save_wellness([cloud(1, hrv_ms=70), cloud(1, hrv_ms=72)], "mifitness_cloud")
        ref = self.analysis()["dimensions"]["hrv_ms"]["reference"]
        self.assertEqual(ref["sample_count"], 7)
        self.assertEqual(ref["history_sample_count"], 7)
        self.assertAlmostEqual(ref["mean"], (6*60+72)/7)
        self.assertEqual(len(set(ref["sample_dates"])), 7)
        self.assertNotIn(day(), ref["sample_dates"])
        wide = self.analysis(history_days=8)["dimensions"]["hrv_ms"]["reference"]
        self.assertEqual(wide["sample_count"], 8)
        self.assertIn(day(8), wide["sample_dates"])

    def test_unknown_current_identity_does_not_borrow_a_reference(self):
        self.s.store.save_wellness([cloud(device=None)], "mifitness_cloud")
        result = self.analysis()
        self.assertEqual(result["dimensions"]["sleep_hours"]["reference"]["sample_count"], 0)
        self.assertEqual(result["dimensions"]["hrv_ms"]["reference"]["sample_count"], 0)
        self.assertEqual(result["dimensions"]["resting_hr_bpm"]["reference"]["sample_count"], 7)
        self.s.store.save_wellness([cloud(hrv_type=None)], "mifitness_cloud")
        result = self.analysis()
        self.assertEqual(result["dimensions"]["sleep_hours"]["reference"]["sample_count"], 7)
        self.assertEqual(result["dimensions"]["hrv_ms"]["reference"]["sample_count"], 0)

    def test_missing_current_field_is_not_filled_from_history(self):
        self.s.store.save_wellness([cloud(sleep_hours=None)], "mifitness_cloud")
        dim = self.analysis()["dimensions"]["sleep_hours"]
        self.assertIsNone(dim["current"])
        self.assertIsNone(dim["delta"])
        self.assertEqual(dim["reference"]["sample_count"], 0)
        self.assertEqual(dim["reference"]["history_sample_count"], 7)
        self.assertEqual(dim["reference"]["comparison_status"], "current_missing")

    def test_snapshot_dates_can_be_used_without_merged_historical_rows(self):
        wellness = [r for r in self.s.store.records("wellness") if r["date"] == day()]
        result = analyze([], wellness, as_of=day(), provenance=self.s.store.wellness_provenance())
        ref = result["dimensions"]["hrv_ms"]["reference"]
        self.assertEqual(ref["mean"], 60)
        self.assertEqual(ref["sample_count"], 7)
        self.assertEqual(ref["history_sample_count"], 7)

    def test_bedtime_uses_circular_mean_of_matched_snapshots(self):
        self.s.store.save_wellness([cloud(i, bedtime=("23:50" if i%2 else "00:10") if i<=6 else None)
                                   for i in range(1,8)], "mifitness_cloud")
        ref = self.analysis()["dimensions"]["bedtime"]["reference"]
        self.assertEqual(ref["sample_count"], 6)
        self.assertEqual(ref["mean"], "00:00")

    def test_explicit_manual_summary_preserves_existing_override_semantics(self):
        self.s.call("import_baseline", {"record": {
            "period_start": day(7), "period_end": day(1), "sample_count": 3,
            "sleep_hours": 9, "hrv_ms": 55, "hrv_type": "OVERNIGHT_V1",
            "device": "band-a", "bedtime": "00:10"}})
        result = self.analysis()
        for key, value in (("sleep_hours",9),("hrv_ms",55),("bedtime","00:10")):
            ref = result["dimensions"][key]["reference"]
            self.assertEqual(ref["source"], "manual_summary")
            self.assertEqual(ref["selection_basis"], "manual_summary")
            self.assertEqual(ref["mean"], value)
            self.assertNotIn("series", ref)
            self.assertNotIn("sample_dates", ref)

    def test_summary_and_human_report_the_actual_reference_source(self):
        result = self.analysis()
        summary = self.analysis(detail="summary")
        for key in ("sleep_hours", "hrv_ms", "resting_hr_bpm"):
            for field in ("series","sample_dates","selection_basis"):
                self.assertEqual(summary["dimensions"][key]["reference"][field],
                                 result["dimensions"][key]["reference"][field])
        human = self.analysis(detail="human")["text"]
        self.assertIn("小米本地记录 / ring-b", human)
        self.assertIn("小米云端 / band-a / OVERNIGHT_V1", human)
        self.assertIn("7 天", human)

    def test_planner_uses_recovered_baseline_for_quality_and_real_caution(self):
        self.add_training()
        self.s.store.save_wellness([{"date": day(), "resting_hr_bpm": 50, "device": "ring-b"}], "mifitness_local")
        normal = self.s.call("propose_plan", {"as_of": day(), "ftp": 200})
        self.assertGreater(normal["plan"]["quality_work_minutes"], 0)
        self.assertEqual(normal["plan"]["quality_assessment"]["recovery"]["status"], "supported_current")
        prepared = self.s.call("prepare_analysis", {"as_of": day(), "ftp": 200, "refresh": False})
        self.assertEqual(prepared["dimensions"]["resting_hr_bpm"]["reference"]["sample_count"], 7)
        self.s.call("start_coaching", {"proposal_id": normal["id"], "as_of": day()})
        self.s.store.save_wellness([{"date": day(), "resting_hr_bpm": 59, "device": "ring-b"}], "mifitness_local")
        review = self.s.call("coach_review", {"as_of": day(), "ftp": 200})
        self.assertIn("resting_hr_bpm", review["current_recovery"]["caution_flags"])
        updated = self.s.call("update_coaching", {"as_of": day(), "ftp": 200})
        p = updated["plan"]
        self.assertEqual(p["quality_work_minutes"], normal["plan"]["quality_work_minutes"])
        self.assertEqual(p["recovery_assessment"]["state"], "isolated_signal")
        self.assertNotIn("current_recovery_unavailable", p["quality_assessment"]["blocked_reasons"])
        self.assertFalse(p["planning_limits"]["recovery_adjustment"]["applied"])
