"""Synthetic volume planning regressions: recording gaps are not recovery signals."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import unittest

from indoor_coach.planning import recommend
from indoor_coach.training import daily_history, recent_history
from indoor_coach.projection import human_plan, proposal_summary
from indoor_coach.service import Service
from indoor_coach.workout_export import preview, validate_export

DAY = date(2040, 5, 20)


def ride(offset, minutes, ident=None, **changes):
    return {"id": ident or f"ride-{offset}", "date": (DAY-timedelta(days=offset)).isoformat(),
            "source": "UPLOAD", "sport": "VirtualRide", "indoor": True,
            "duration_s": minutes*60, "normalized_power_w": 150, **changes}


def analysis(rows=None, declarations=(), sync_days=None, quarantined=()):
    rows = rows if rows is not None else [ride(12,50),ride(10,110),ride(8,80),ride(2,110)]
    daily = daily_history(rows, DAY.isoformat(), 200, training_days=declarations,
                          sync_days=sync_days, quarantined=quarantined)
    return {"as_of": DAY.isoformat(), "ftp_w": 200, "caution_flags": [],
            "dimensions": {k: {"current": v, "reference": {"sample_count": 7}}
                           for k,v in (("sleep_hours",8),("hrv_ms",65),("resting_hr_bpm",48))},
            "activities": [], "load": {"tss_complete": True},
            "training_history": recent_history(daily)}


GOAL = {"type":"general","weekly_hours":6,"weekly_sessions":3,"preferred_protocol":"conservative"}


class ObservedVolumeTests(unittest.TestCase):
    def test_gaps_keep_rides_and_repeated_long_session_without_inventing_rest(self):
        a=analysis()
        p=recommend(a,goal=GOAL)
        self.assertEqual(a["training_history"]["complete_weeks"],0)
        self.assertEqual(p["planned_minutes"],240)
        self.assertEqual(sorted(w["duration_minutes"] for w in p["week_plan"] if w["steps"]),[65,65,110])
        self.assertEqual(p["quality_work_minutes"],0)
        limits=p["planning_limits"]
        self.assertEqual(limits["weekly_increase_pct"],0)
        self.assertFalse(limits["recovery_adjustment"]["applied"])
        observed=limits["volume_evidence"]["observed_seven_day_window"]
        self.assertEqual(observed["minutes"],240)
        self.assertEqual(set(observed["activity_ids"]),{"ride-12","ride-10","ride-8"})
        self.assertEqual((date.fromisoformat(observed["end"])-date.fromisoformat(observed["start"])).days,6)
        self.assertFalse(limits["volume_evidence"]["unknown_days_imply_rest"])

    def test_missing_health_changes_quality_confidence_not_observed_volume(self):
        a=analysis()
        normal=recommend(a,goal=GOAL,protocol="threshold")
        a["dimensions"]={}
        missing=recommend(a,goal=GOAL,protocol="threshold")
        self.assertEqual(normal["planned_minutes"],missing["planned_minutes"])
        self.assertEqual(missing["planned_minutes"],240)
        self.assertFalse(missing["planning_limits"]["recovery_adjustment"]["applied"])
        self.assertIn("current_recovery_unavailable",missing["constraint_reasons"])

    def test_single_long_ride_is_not_multiplied_by_requested_sessions(self):
        p=recommend(analysis([ride(2,130)]),goal={**GOAL,"weekly_sessions":7})
        self.assertEqual(p["planning_limits"]["weekly_minutes_cap"],130)
        self.assertLessEqual(p["planned_minutes"],130)
        self.assertIsNone(p["planning_limits"]["volume_evidence"]["repeated_long_session_minutes"])

    def test_measured_duration_without_power_is_not_discarded_or_given_fake_load(self):
        p=recommend(analysis([ride(2,130,normalized_power_w=None)]),goal=GOAL)
        self.assertEqual(p["planned_minutes"],130)
        self.assertIsNone(p["planning_limits"]["weekly_tss_proxy_cap"])
        self.assertEqual(p["quality_work_minutes"],0)

    def test_unknown_gap_and_confirmed_rest_get_different_plans(self):
        rows=[ride(12,70),ride(10,110),ride(8,60)]
        unconfirmed=recommend(analysis(rows),goal=GOAL)
        rest=[{"date":(DAY-timedelta(days=i)).isoformat(),"status":"rest"} for i in range(7)]
        confirmed=recommend(analysis(rows,rest),goal=GOAL)
        self.assertEqual(unconfirmed["planned_minutes"],240)
        self.assertIn("recent_training_unconfirmed",unconfirmed["constraint_reasons"])
        self.assertEqual(confirmed["planned_minutes"],90)
        self.assertEqual(confirmed["planning_limits"]["cap_basis"],"confirmed_rest_reentry")
        self.assertFalse(confirmed["planning_limits"]["recovery_adjustment"]["applied"])

    def test_isolated_caution_does_not_reduce_volume_and_stale_flag_is_separate(self):
        a=analysis()
        a["caution_flags"]=["sleep_hours"]
        current=recommend(a,goal=GOAL)
        self.assertEqual(current["planning_limits"]["weekly_minutes_cap"],240)
        self.assertEqual(current["recovery_assessment"]["state"],"isolated_signal")
        self.assertFalse(current["planning_limits"]["recovery_adjustment"]["applied"])
        self.assertLessEqual(current["planned_tss_proxy_range"][1],
                             current["planning_limits"]["weekly_tss_proxy_cap"]+.01)
        a.update(as_of=(DAY-timedelta(days=1)).isoformat(),data_age_days=1)
        stale=recommend(a,goal=GOAL,as_of=DAY.isoformat())
        self.assertEqual(stale["planned_minutes"],240)
        self.assertFalse(stale["planning_limits"]["recovery_adjustment"]["applied"])
        self.assertEqual(stale["planning_limits"]["recovery_adjustment"]["stale_flags"],["sleep_hours"])
        self.assertEqual(stale["quality_work_minutes"],0)

    def test_no_history_starter_is_separate_and_respects_requested_sessions(self):
        p=recommend(analysis([]),goal={**GOAL,"weekly_sessions":1})
        self.assertEqual(p["planned_minutes"],30)
        self.assertEqual(p["planning_limits"]["cap_basis"],"no_measured_history_starter")
        self.assertIn("starter_volume_limit",p["constraint_reasons"])

    def test_old_record_is_explicit_reference_and_out_of_window_is_not_used(self):
        p=recommend(analysis([ride(20,130)]),goal=GOAL)
        self.assertEqual(p["planned_minutes"],130)
        self.assertEqual(p["planning_limits"]["cap_basis"],"older_observed_seven_day_volume")
        self.assertIn("recent_training_unconfirmed",p["constraint_reasons"])
        none=recommend(analysis([ride(28,130)]),goal=GOAL)
        self.assertEqual(none["planning_limits"]["cap_basis"],"no_measured_history_starter")

    def test_ineligible_records_cannot_raise_reference(self):
        valid=ride(2,110)
        rows=[valid,dict(valid),ride(1,300,source="STRAVA"),ride(0,300,source="MANUAL"),
              ride(3,300,value_provenance="estimated"),ride(4,300,indoor=False),
              ride(-1,300),ride(5,300,ident="quarantined")]
        p=recommend(analysis(rows,quarantined={"quarantined"}),goal=GOAL)
        self.assertEqual(p["planning_limits"]["weekly_minutes_cap"],110)
        self.assertEqual(p["planning_limits"]["volume_evidence"]["observed_session_count"],1)

    def test_partial_day_retains_valid_sibling_duration_without_claiming_complete(self):
        rows=[ride(2,110),ride(2,40,ident="missing",duration_s=None)]
        a=analysis(rows,sync_days={rows[0]["date"]:"partial"})
        self.assertEqual(a["training_history"]["complete_weeks"],0)
        p=recommend(a,goal=GOAL)
        self.assertEqual(p["planned_minutes"],110)
        self.assertEqual(p["planning_limits"]["volume_evidence"]["coverage"],"incomplete")

    def test_one_complete_week_is_not_mistaken_for_no_training(self):
        rows=[ride(2,110),ride(5,50)]
        declarations=[{"date":(DAY-timedelta(days=i)).isoformat(),
                       "status":"complete" if i in (2,5) else "rest"} for i in range(7)]
        p=recommend(analysis(rows,declarations),goal=GOAL)
        self.assertEqual(p["planning_limits"]["cap_basis"],"single_complete_week")
        self.assertEqual(p["planned_minutes"],160)
        self.assertEqual(p["planning_limits"]["weekly_increase_pct"],0)

    def test_availability_goal_and_single_session_limit_remain_hard_constraints(self):
        for goal in ({**GOAL,"weekly_hours":2}, {**GOAL,"max_session_minutes":45},
                     {**GOAL,"availability":{"1":35,"3":55,"6":100}},
                     {**GOAL,"weekly_sessions":1}, {**GOAL,"availability":{}}):
            with self.subTest(goal=goal):
                p=recommend(analysis(),goal=goal)
                self.assertLessEqual(p["planned_minutes"],goal["weekly_hours"]*60)
                self.assertLessEqual(p["sessions"],goal["weekly_sessions"])
                for w in p["week_plan"]:
                    available=goal.get("availability",{}).get(str(date.fromisoformat(w["date"]).isoweekday()),0) if "availability" in goal else 150
                    self.assertLessEqual(w["duration_minutes"],min(goal.get("max_session_minutes",150),available))
                    self.assertEqual(w["duration_minutes"],sum(s["duration_minutes"] for s in w["steps"]))

    def test_small_recovery_ride_alone_cannot_gain_duration_from_high_target(self):
        p=recommend(analysis([ride(2,12)]),goal=GOAL)
        self.assertEqual(p["planned_minutes"],0)
        self.assertLess(p["planning_limits"]["single_session_minutes_cap"],20)

    def test_low_observed_power_load_can_still_bound_time(self):
        p=recommend(analysis([ride(2,130,normalized_power_w=85)]),goal=GOAL)
        self.assertLess(p["planned_minutes"],130)
        self.assertIn("recent_load_ceiling",p["constraint_reasons"])

    def test_human_and_summary_explain_coverage_and_reduction_separately(self):
        p=recommend(analysis(),goal=GOAL)
        output=human_plan({"plan":p})
        self.assertIn("记录尚未覆盖全周，按已完成时长安排本轮",output)
        self.assertIn("当前恢复支持按计划训练",output)
        self.assertFalse(p["planning_limits"]["recovery_adjustment"]["applied"])
        self.assertEqual(proposal_summary({"plan":p})["plan"]["planning_limits"],p["planning_limits"])

    def test_service_reuses_goal_and_history_without_mutating_inputs(self):
        svc=Service(":memory:")
        self.addCleanup(svc.store.close)
        rows=[ride(12,50),ride(10,110),ride(8,80),ride(2,110)]
        svc.call("import_activities",{"records":rows})
        svc.call("set_goal",{"goal":GOAL})
        before=deepcopy(svc.store.records("activity"))
        saved=svc.call("get_goal",{})["goal"]
        p=svc.call("propose_plan",{"as_of":DAY.isoformat(),"ftp":200})["plan"]
        self.assertEqual(p["planned_minutes"],240)
        self.assertEqual(p["goal"]["weekly_hours"],GOAL["weekly_hours"])
        self.assertEqual(svc.call("get_goal",{})["goal"],saved)
        self.assertEqual(svc.store.records("activity"),before)

    def test_long_endurance_can_be_exported_without_changing_duration(self):
        svc=Service(":memory:")
        self.addCleanup(svc.store.close)
        p=recommend(analysis([ride(3,180)]),goal={**GOAL,"weekly_sessions":1,"max_session_minutes":240})
        self.assertEqual(p["planned_minutes"],180)
        saved=svc.store.proposal(p)
        now=datetime(2040,5,20,tzinfo=timezone.utc)
        exported=preview(saved,"123","UTC",200,selection="week",now=now)
        payload=validate_export(exported,now=now)
        self.assertEqual(payload["courses"][0]["total_seconds"],180*60)
        self.assertTrue(all(step["seconds"]<=7200 for step in payload["courses"][0]["steps"]))
