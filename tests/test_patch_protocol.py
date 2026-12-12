"""Synthetic fixtures: fixed dates in 2040 are fictional, no user records.

Covers the final patch: effective baseline days, ramp-rate basis, and the
evidence-first protocol being wired into results and prompts.
"""
import asyncio
import unittest

from indoor_coach.analysis import analyze
from indoor_coach.service import Service
from indoor_coach.store import Store


class EffectiveBaselineTests(unittest.TestCase):
    def test_effective_days_is_reported_separately_from_the_window(self):
        wellness = [{"date": f"2040-11-{day:02d}", "sleep_hours": 7.0} for day in (1, 2, 3)]
        result = analyze([], wellness, None, "2040-11-15", 200, window_days=28)
        self.assertEqual(result["reference_window_days"], 28)
        self.assertEqual(result["reference_window"]["effective_days"], 3)
        self.assertTrue(any("usable data" in text for text in result["limitations"]))

    def test_full_coverage_keeps_the_plain_wording(self):
        from datetime import date, timedelta
        start = date(2040, 11, 15) - timedelta(days=28)
        wellness = [{"date": (start + timedelta(days=offset)).isoformat(), "sleep_hours": 7.0}
                    for offset in range(28)]
        result = analyze([], wellness, None, "2040-11-15", 200, window_days=28)
        self.assertEqual(result["reference_window"]["effective_days"], 28)
        self.assertFalse(any("usable data" in text for text in result["limitations"]))


class RampRateBasisTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_basis_survives_the_round_trip(self):
        self.store.remember_load_model([
            {"date": "2040-11-01", "ctl": 20.0, "atl": 18.0, "ramp_rate": None,
             "ramp_rate_basis": None},
            {"date": "2040-11-02", "ctl": 25.0, "atl": 20.0, "ramp_rate": 5.0,
             "ramp_rate_basis": "ctl_delta_7d"},
        ])
        latest = self.store.load_model_on("2040-11-02")
        self.assertEqual(latest["ramp_rate"], 5.0)
        self.assertEqual(latest["ramp_rate_basis"], "ctl_delta_7d")
        earlier = self.store.load_model_on("2040-11-01")
        self.assertIsNone(earlier["ramp_rate_basis"])


class ProtocolWiringTests(unittest.TestCase):
    def test_analysis_carries_the_protocol_version(self):
        from indoor_coach.evidence import PROTOCOL_VERSION
        svc = Service(":memory:")
        self.addCleanup(svc.store.close)
        result = svc.call("analyze", {"as_of": "2040-11-15"})
        self.assertEqual(result["protocol_version"], PROTOCOL_VERSION)
        self.assertIn("disclosures", result["data_review"])
        self.assertEqual(result["data_review"]["evidence_workflow"]["workflow_version"], PROTOCOL_VERSION)

    def test_protocol_prompt_is_registered(self):
        from indoor_coach import mcp_server
        prompts = asyncio.run(mcp_server.mcp.list_prompts())
        names = {p.name for p in prompts}
        self.assertIn("coach_protocol", names)
        self.assertIn("evidence_first_review", names)

    def test_protocol_text_covers_the_new_rules(self):
        from indoor_coach.evidence import AGENT_WORKFLOW_PROMPT as text
        for phrase in ("value provenance", "disclosures", "one_sided_fields", "prune_proposals"):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
