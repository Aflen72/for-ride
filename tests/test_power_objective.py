"""Synthetic power objectives: individual numbers cannot manufacture capacity."""
from copy import deepcopy
import unittest

from indoor_coach import coaching
from indoor_coach.planning import recommend
from indoor_coach.protocols import training_objective, validate_goal
from indoor_coach.projection import project
from indoor_coach.service import Service
from test_protocols import clean_analysis


class PowerObjectiveTests(unittest.TestCase):
    def test_no_numeric_target_still_has_power_direction(self):
        plan = recommend(clean_analysis())
        self.assertEqual(plan["goal"], {"type": "ftp"})
        objective = plan["training_objective"]
        self.assertEqual(objective["direction"], "sustainable_power")
        self.assertEqual(objective["ftp"], {"current": 200, "target": None, "gap": None})
        self.assertEqual(objective["power_to_weight"], {"current": None, "target": None, "gap": None})
        self.assertGreater(plan["quality_work_minutes"], 0)
        self.assertTrue(plan["training_focus"])

    def test_target_watts_work_without_weight_and_missing_wkg_target_is_retained(self):
        objective = training_objective({"target_ftp_w": 250, "target_wkg": 4}, 200)
        self.assertEqual(objective["ftp"], {"current": 200, "target": 250, "gap": 50})
        self.assertEqual(objective["power_to_weight"], {"current": None, "target": 4, "gap": None})
        self.assertIsNone(objective["wkg_target_at_current_weight"])
        self.assertEqual(objective["weight_strategy"], "power_first")

    def test_both_targets_are_separate_and_wkg_equivalence_has_explicit_assumption(self):
        objective = training_objective({"target_ftp_w": 250, "target_wkg": 4}, 200,
                                       {"weight_kg": 75, "weight_observed_at": "2040-04-25", "weight_source": "synthetic"})
        self.assertEqual(objective["ftp"]["gap"], 50)
        self.assertEqual(objective["power_to_weight"], {"current": 2.67, "target": 4, "gap": 1.33})
        self.assertEqual(objective["wkg_target_at_current_weight"],
                         {"ftp_w": 300, "gap_w": 100, "assumption": "unchanged_recorded_weight"})
        self.assertEqual(objective["weight_observed_at"], "2040-04-25")

    def test_weight_without_ftp_does_not_manufacture_power(self):
        objective = training_objective({"target_wkg": 4}, None, {"weight_kg": 75})
        self.assertIsNone(objective["ftp"]["current"])
        self.assertIsNone(objective["power_to_weight"]["current"])
        self.assertEqual(objective["wkg_target_at_current_weight"]["ftp_w"], 300)
        self.assertIsNone(objective["wkg_target_at_current_weight"]["gap_w"])

    def test_bigger_targets_near_deadlines_and_old_labels_do_not_change_prescription(self):
        a = clean_analysis()
        base = recommend(a)
        for label in ("general", "ftp", "endurance", "event", "weight"):
            with self.subTest(label=label):
                plan = recommend(a, goal={"type": label, "target_ftp_w": 600,
                                         "target_wkg": 8, "target_date": "2040-05-02"})
                self.assertEqual(plan["week_plan"], base["week_plan"])
                self.assertEqual(plan["training_objective"]["direction"], "sustainable_power")

    def test_same_goal_respects_different_training_bases(self):
        a = clean_analysis()
        starter = deepcopy(a)
        starter["training_history"] = {}
        goal = {"target_ftp_w": 250}
        established = recommend(a, goal=goal)
        beginning = recommend(starter, goal=goal)
        self.assertGreater(established["planned_minutes"], beginning["planned_minutes"])
        self.assertGreater(established["quality_work_minutes"], 0)
        self.assertEqual(beginning["quality_work_minutes"], 0)
        self.assertEqual(established["training_objective"], beginning["training_objective"])

    def test_goal_watts_validation_rejects_invalid_values(self):
        for value in (True, 0, 701, float("nan"), float("inf"), "250"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_goal({"target_ftp_w": value})


class PowerObjectiveServiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = Service(":memory:")
        self.addCleanup(self.svc.store.close)
        self.args = {"as_of": "2040-05-01", "ftp": 200}

    def test_round_trip_current_goal_and_all_analysis_views_without_weight(self):
        saved = self.svc.call("set_goal", {"goal": {"target_ftp_w": 250, "target_wkg": 4}})["goal"]
        self.assertEqual(saved["type"], "ftp")
        full = self.svc.call("analyze", self.args)
        compact = self.svc.call("analyze", {**self.args, "detail": "summary"})
        human = self.svc.call("analyze", {**self.args, "detail": "human"})["text"]
        self.assertEqual(compact["training_objective"], full["training_objective"])
        self.assertEqual(full["training_objective"]["ftp"]["gap"], 50)
        self.assertIn("250 W", human)
        self.assertIn("4 W/kg", human)
        self.assertIn("暂不可计算", human)
        self.assertEqual(self.svc.call("get_goal", {})["goal"], saved)

    def test_no_goal_analysis_does_not_write_a_personal_default(self):
        result = self.svc.call("analyze", self.args)
        self.assertEqual(result["training_objective"]["direction"], "sustainable_power")
        self.assertIsNone(self.svc.call("get_goal", {})["goal"])

    def test_plan_and_active_review_preserve_objective_in_human_and_summary(self):
        goal = {"target_ftp_w": 250}
        self.svc.call("set_goal", {"goal": goal})
        plan = recommend(clean_analysis(), goal=goal)
        plan["ftp_basis"] = {"watts": 200, "source": "manual"}
        proposal = {"id": "synthetic", "status": "proposed", "plan": plan}
        compact = project("propose_plan", proposal, "summary")
        human = project("propose_plan", proposal, "human")["text"]
        self.assertEqual(compact["plan"]["training_objective"], plan["training_objective"])
        self.assertEqual(compact["plan"]["training_focus"], plan["training_focus"])
        self.assertIn("250 W", human)
        self.assertIn("本周重点", human)
        coaching.start(self.svc.store, proposal, self.args["as_of"])
        result = self.svc.call("coach_review", self.args)
        self.assertEqual(result["training_objective"], plan["training_objective"])
        self.assertIn("250 W", self.svc.call("coach_review", {**self.args, "detail": "human"})["text"])

    def test_profile_weight_changes_wkg_context_not_stored_ftp_or_target(self):
        self.svc.call("set_goal", {"goal": {"target_wkg": 4}})
        self.svc.store.put_many("athlete", [{"id": "current", "weight_kg": 80}])
        first = self.svc.call("analyze", self.args)
        self.svc.store.put_many("athlete", [{"id": "current", "weight_kg": 75}])
        second = self.svc.call("analyze", self.args)
        self.assertEqual(first["ftp_w"], second["ftp_w"])
        self.assertNotEqual(first["training_objective"]["power_to_weight"]["current"],
                            second["training_objective"]["power_to_weight"]["current"])
        self.assertNotEqual(first["data_review"]["snapshot_id"], second["data_review"]["snapshot_id"])
        self.assertEqual(self.svc.call("get_goal", {})["goal"]["target_wkg"], 4)

    def test_inactive_coach_still_exposes_direction(self):
        result = self.svc.call("coach_review", self.args)
        self.assertEqual(result["status"], "no_active_block")
        self.assertEqual(result["training_objective"]["direction"], "sustainable_power")
        self.assertIn("尚未设置数值目标", self.svc.call("coach_review", {**self.args, "detail": "human"})["text"])
