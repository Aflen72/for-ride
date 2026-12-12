"""Synthetic fixtures: fixed dates in 2040/2999 are fictional, no user records.

Covers the three remediation behaviours:
* value provenance is a declared field, not inferred from the source name alone;
* self-reported / estimated TSS is counted in load but flagged as not measured;
* the selected target prefers measured HR-zone evidence over mere recency;
* drafts expose expiry and supersede flags instead of silently rotting.
"""
import unittest

from indoor_coach.analysis import analyze
from indoor_coach.evidence import evidence_context
from indoor_coach.review import review_data
from indoor_coach.service import TOOLS, Service
from indoor_coach.store import Store, validate


def _measured(**patch):
    row = {"id": "m1", "date": "2040-11-25", "source": "UPLOAD", "sport": "VirtualRide",
           "indoor": True, "duration_s": 3600, "avg_power_w": 144.0,
           "normalized_power_w": 163.0, "avg_hr_bpm": 144.0}
    row.update(patch)
    return row


def _self_reported(**patch):
    row = {"id": "manual-1", "date": "2040-11-27", "source": "MANUAL", "sport": "VirtualRide",
           "indoor": True, "duration_s": 5220, "avg_power_w": 130.0,
           "normalized_power_w": 130.0, "avg_hr_bpm": 132.0,
           "value_provenance": "self_reported", "cadence_rpm": 90,
           "notes": "phone was off; completed the course, no make-up session"}
    row.update(patch)
    return row


class ValueProvenanceSchemaTests(unittest.TestCase):
    def test_declared_provenance_accepted(self):
        for value in ("measured", "self_reported", "estimated"):
            self.assertEqual(validate(_self_reported(value_provenance=value), "activity")["value_provenance"], value)

    def test_bogus_provenance_rejected(self):
        with self.assertRaises(ValueError):
            validate(_self_reported(value_provenance="vibes"), "activity")

    def test_notes_and_cadence_bounds(self):
        with self.assertRaises(ValueError):
            validate(_self_reported(notes="x" * 501), "activity")
        with self.assertRaises(ValueError):
            validate(_self_reported(cadence_rpm=300), "activity")


class LoadAccountingTests(unittest.TestCase):
    def test_self_reported_tss_counted_and_flagged(self):
        result = analyze([_measured(), _self_reported()], [], None, "2040-11-27", 192)
        load = result["load"]
        self.assertTrue(load["tss_includes_estimates"])
        self.assertEqual(load["self_reported_tss_count"], 1)
        # Every session has a TSS, so the window is complete on its own terms...
        self.assertTrue(load["tss_complete"])
        # ...but the estimate must still be visible and additive.
        self.assertAlmostEqual(load["known_minutes"], 147.0, places=1)
        self.assertAlmostEqual(load["estimated_tss_known_only"], 138.6, places=1)
        self.assertTrue(any("self-reported" in w for w in result["warnings"]))
        self.assertEqual(load["restricted_count_scope"], "seven_day_load_window")
        self.assertEqual(load["load_window"], {"oldest": "2040-11-21", "newest": "2040-11-27"})

    def test_measured_only_load_is_not_flagged(self):
        result = analyze([_measured()], [], None, "2040-11-25", 192)
        self.assertFalse(result["load"]["tss_includes_estimates"])
        self.assertEqual(result["load"]["self_reported_tss_count"], 0)

    def test_legacy_manual_row_without_declaration_is_treated_as_recalled(self):
        legacy = _self_reported()
        legacy.pop("value_provenance")
        result = analyze([_measured(), legacy], [], None, "2040-11-27", 192)
        self.assertEqual(result["load"]["self_reported_tss_count"], 1)


class TargetSelectionTests(unittest.TestCase):
    def test_newer_self_reported_row_does_not_displace_measured_target(self):
        measured = _measured(id="measured", date="2040-11-15")
        measured["hr_zone_upper_bpm"] = [110, 130, 150, 170, 190]
        measured["hr_zone_time_s"] = [0, 3000, 600, 0, 0]
        manual = _self_reported(id="manual-late", date="2040-11-16",
                                hr_zone_upper_bpm=None, hr_zone_time_s=None)
        result = evidence_context([measured, manual], "2040-11-17")
        self.assertEqual(result["target"]["id"], "measured")
        self.assertEqual(result["target_selection"]["method"], "latest_measured_with_hr_zone_evidence")
        self.assertIsNotNone(result["heart_rate_evidence"]["zone_time_s"])
        self.assertNotIn("valid_target_hr_boundaries_missing", result["missing_evidence"])

    def test_falls_back_to_latest_when_no_row_has_zones(self):
        a = _measured(id="a", date="2040-11-15", hr_zone_upper_bpm=None, hr_zone_time_s=None)
        b = _measured(id="b", date="2040-11-16", hr_zone_upper_bpm=None, hr_zone_time_s=None)
        result = evidence_context([a, b], "2040-11-17")
        self.assertEqual(result["target"]["id"], "b")
        self.assertEqual(result["target_selection"]["method"], "latest_eligible_date_then_id")


class ProposalLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    @staticmethod
    def _plan(day, minutes):
        return {"next_workout": {"date": day, "duration_minutes": minutes},
                "week_overview": [{"date": day, "kind": "endurance", "duration_minutes": minutes}]}

    def test_past_drafts_are_expired_and_superseded(self):
        first = self.store.proposal(self._plan("2020-01-01", 55))
        second = self.store.proposal(self._plan("2020-01-01", 40))
        self.assertTrue(first["expired"])
        rows = {row["id"]: row for row in self.store.proposals()}
        self.assertTrue(rows[first["id"]]["expired"])
        self.assertEqual(rows[first["id"]]["superseded_by"], second["id"])
        self.assertIsNone(rows[second["id"]]["superseded_by"])

    def test_future_draft_is_not_expired(self):
        plan = self.store.proposal(self._plan("2999-01-01", 55))
        self.assertFalse(plan["expired"])
        self.assertIsNone(plan["superseded_by"])

    def test_page_exposes_lifecycle_flags(self):
        self.store.proposal(self._plan("2020-01-01", 55))
        page = self.store.proposal_page(limit=5)
        self.assertTrue(page["items"])
        self.assertIn("expired", page["items"][0])
        self.assertIn("superseded_by", page["items"][0])


class LoadAnchorTests(unittest.TestCase):
    """A stale recovery day must not hide training that was already recorded."""

    def _wellness(self):
        return [{"date": "2040-11-30", "sleep_hours": 7.0, "hrv_ms": 60.0,
                 "hrv_type": "RMSSD", "device": "Synthetic Band"}]

    def _ride_today(self):
        return _measured(id="today", date="2040-12-01", duration_s=7200,
                         normalized_power_w=131.0, avg_power_w=130.0)

    def test_activity_after_last_wellness_day_counts_when_anchor_is_requested_day(self):
        result = analyze([self._ride_today()], self._wellness(), None, "2040-11-30", 192,
                         load_as_of="2040-12-01")
        self.assertEqual(result["load"]["load_window"], {"oldest": "2040-11-25", "newest": "2040-12-01"})
        self.assertEqual([a["id"] for a in result["activities"]], ["today"])
        self.assertIsNotNone(result["activities"][0]["estimated_tss"])

    def test_without_anchor_the_ride_stays_outside_the_window(self):
        result = analyze([self._ride_today()], self._wellness(), None, "2040-11-30", 192)
        self.assertEqual(result["activities"], [])
        self.assertIsNone(result["load"]["estimated_tss_known_only"])


class DisclosureAndPruneTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    @staticmethod
    def _plan(day, minutes):
        return {"next_workout": {"date": day, "duration_minutes": minutes},
                "week_overview": [{"date": day, "kind": "endurance", "duration_minutes": minutes}]}

    def test_estimated_load_is_disclosed_but_not_blocking(self):
        analysis = {"activities": [{"id": "a"}], "ftp_w": 200, "dimensions": {},
                    "load": {"tss_complete": True, "tss_includes_estimates": True,
                             "self_reported_tss_count": 1}}
        review = review_data(analysis, {"missing_evidence": [], "data_access": {}}, [])
        self.assertEqual(review["issues"], [])
        self.assertEqual([d["code"] for d in review["disclosures"]], ["self_reported_load_values"])
        self.assertEqual(review["status"], "usable")
        self.assertEqual(review["recommendation_permission"], "template_only")

    def test_prune_dry_run_then_confirm(self):
        self.store.proposal(self._plan("2020-01-01", 55))
        self.store.proposal(self._plan("2020-01-02", 40))
        stale = self.store.proposal(self._plan("2020-01-03", 55))
        self.store.proposal(self._plan("2020-01-03", 40))
        future = self.store.proposal(self._plan("2999-01-01", 55))

        dry = self.store.prune_proposals()
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["deleted"], 0)
        self.assertEqual(dry["would_delete"], 4)
        self.assertEqual(dry["kept"], 1)
        self.assertEqual(dry["reasons"][stale["id"]], "superseded")
        self.assertEqual(len(self.store.proposals()), 5)

        done = self.store.prune_proposals(confirm=True)
        self.assertFalse(done["dry_run"])
        self.assertEqual(done["deleted"], 4)
        self.assertEqual([p["id"] for p in self.store.proposals()], [future["id"]])

    def test_prune_tool_is_registered_and_dry_by_default(self):
        svc = Service(":memory:")
        self.addCleanup(svc.store.close)
        self.assertIn("prune_proposals", TOOLS)
        self.assertTrue(svc.call("prune_proposals", {})["dry_run"])


if __name__ == "__main__":
    unittest.main()
