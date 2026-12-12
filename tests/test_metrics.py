"""Numerical regressions on synthetic elapsed-time and missing-data fixtures."""
from datetime import date, timedelta
import unittest

from indoor_coach import metrics


def steady(step=10):
    time = list(range(0, 3601, step))
    return {"time": time, "watts": [200]*len(time),
            "heartrate": [140 if t < 1800 else 155 for t in time]}


class DecouplingTests(unittest.TestCase):
    def calc(self, s, **kw):
        return metrics.decoupling(s, ftp=300, trim_start_s=0, trim_end_s=0, **kw)

    def test_elapsed_halves_have_known_answer(self):
        result = self.calc(steady())
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["decoupling_pct"], (1-140/155)*100, places=2)
        self.assertEqual(result["half_coverage"], [1, 1])

    def test_irregular_sampling_does_not_change_time_weighted_answer(self):
        s = steady(1)
        indexes = [i for i, t in enumerate(s["time"]) if t < 900 or t % 30 == 0]
        irregular = {k: [v[i] for i in indexes] for k, v in s.items()}
        self.assertEqual(self.calc(s)["decoupling_pct"], self.calc(irregular)["decoupling_pct"])

    def test_large_gaps_do_not_become_observed_time(self):
        s = steady()
        indexes = [i for i, t in enumerate(s["time"]) if not 900 < t < 1500]
        result = self.calc({k: [v[i] for i in indexes] for k, v in s.items()})
        self.assertEqual(result["status"], "insufficient_coverage")

    def test_missing_or_coasting_half_is_not_compressed_away(self):
        for value in (None, 0):
            s = steady()
            s["watts"][:180] = [value]*180
            self.assertEqual(self.calc(s)["status"], "insufficient_coverage")

    def test_power_change_withholds_threshold_judgement(self):
        s = steady()
        s["watts"][180:] = [260]*181
        result = self.calc(s)
        self.assertEqual(result["status"], "not_steady")
        self.assertIsNone(result["exceeds_threshold"])

    def test_interval_variation_is_not_hidden_by_equal_half_averages(self):
        s = steady()
        s["watts"] = [100 if i % 2 else 300 for i in range(361)]
        self.assertEqual(self.calc(s)["status"], "not_steady")

    def test_missing_ftp_and_high_intensity_are_explicit(self):
        self.assertEqual(metrics.decoupling(steady())["status"], "unknown_intensity")
        self.assertEqual(metrics.decoupling(steady(), ftp=200)["status"], "not_endurance")

    def test_default_trims_and_requires_twenty_remaining_minutes(self):
        result = metrics.decoupling(steady(), ftp=300)
        self.assertEqual(result["window_s"], [600, 3300])
        self.assertEqual(result["duration_s"], 2700)
        short = {k: v[:151] for k, v in steady().items()}
        self.assertEqual(metrics.decoupling(short, ftp=300)["status"], "insufficient_duration")

    def test_corrupt_alignment_or_time_is_explicit(self):
        for key, value in (("watts", [200]), ("time", [0]*361)):
            s = steady()
            s[key] = value
            self.assertEqual(self.calc(s)["status"], "invalid_stream")


class ZoneTests(unittest.TestCase):
    def test_different_boundaries_are_not_pooled(self):
        rows = [{"id": str(i), "hr_zone_upper_bpm": bounds, "hr_zone_time_s": [60,120,180]}
                for i, bounds in enumerate(([120,150,200], [130,160,200]))]
        result = metrics.zone_distribution(rows)
        self.assertEqual(len(result["groups"]), 2)
        self.assertEqual(result["groups"][0]["shares_pct"], [16.7,33.3,50.0])
        self.assertNotIn("polarization_index", result)
        self.assertNotIn("pattern", result)

    def test_unknown_or_invalid_zone_configuration_is_skipped(self):
        result = metrics.zone_distribution([{"id":"a","hr_zone_time_s":[1]*7},
                                            {"id":"b","hr_zone_time_s":[1,2],"hr_zone_upper_bpm":[160,120]}])
        self.assertEqual(result["status"], "no_zone_data")
        self.assertEqual(result["skipped"], ["a","b"])


class MonotonyTests(unittest.TestCase):
    def week(self, values):
        monday = date.fromisocalendar(2040,10,1)
        return {(monday+timedelta(days=i)).isoformat(): v for i, v in enumerate(values)}

    def test_only_explicit_zero_days_complete_the_week(self):
        loads = self.week([100,0,60,0,80,0,20])
        row = metrics.monotony_strain(loads)["weeks"][0]
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["load"], 260)
        del loads[next(d for d, v in loads.items() if v == 0)]
        row = metrics.monotony_strain(loads)["weeks"][0]
        self.assertEqual(row["status"], "incomplete_week")
        self.assertEqual(len(row["missing_days"]), 1)

    def test_none_is_missing_and_flat_is_undefined(self):
        self.assertEqual(metrics.monotony_strain(self.week([50]*6+[None]))["weeks"][0]["status"], "incomplete_week")
        self.assertEqual(metrics.monotony_strain(self.week([50]*7))["weeks"][0]["status"], "undefined_variance")
        self.assertEqual(metrics.monotony_strain(self.week([0]*7))["weeks"][0]["status"], "zero_load")


class CorrelationTests(unittest.TestCase):
    def test_future_lag_target_is_excluded(self):
        x = {f"2040-01-{d:02}": d for d in range(1,13)}
        y = {f"2040-01-{d:02}": d for d in range(2,14)}
        result = metrics.lag_correlation(x,y,end="2040-01-12")
        self.assertEqual(result["pairs"],11)
        self.assertEqual(result["r"],1)
        self.assertEqual(result["paired_dates"][-1],{"x":"2040-01-11","y":"2040-01-12"})

    def test_undefined_is_not_reported_as_no_relationship(self):
        x = {f"2040-01-{d:02}": 1 for d in range(1,12)}
        result = metrics.lag_correlation(x,x,lag_days=0)
        self.assertEqual(result["status"],"undefined_variance")
        self.assertNotIn("r",result)

    def test_whole_ride_ratios_do_not_imply_adaptation(self):
        rows = [{"id":str(d),"date":f"2040-01-{d:02}","normalized_power_w":180,"avg_hr_bpm":150-d} for d in range(1,12)]
        result = metrics.efficiency_trend(rows)
        self.assertEqual(result["sessions"],11)
        self.assertEqual(result["status"],"descriptive_only")
        self.assertNotIn("change_pct",result)
