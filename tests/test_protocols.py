"""General goals and constraint-based planning with synthetic histories."""
from datetime import date, timedelta
import unittest
from indoor_coach.analysis import recommend
from indoor_coach.planning import WORKOUT_BLOCKS, ENTRY_WORKOUT_BLOCKS
from indoor_coach.protocols import PROTOCOLS, phase_for, resolve, validate_goal
from indoor_coach.service import Service


def clean_analysis(as_of="2040-05-01"):
    anchor=date.fromisoformat(as_of)
    weeks=[{"start":(anchor-timedelta(days=i*7+6)).isoformat(),
            "end":(anchor-timedelta(days=i*7)).isoformat(),"complete":True,
            "minutes":240,"tss":200,"sessions":4} for i in range(4)]
    return {"as_of":as_of,"ftp_w":200,"caution_flags":[],
            "dimensions":{k:{"current":v,"reference":{"sample_count":14}} for k,v in
                          (("sleep_hours",8),("hrv_ms",60),("resting_hr_bpm",48))},
            "load":{"tss_complete":True,"known_minutes":240},
            "activities":[{"id":"a","date":as_of,"intensity_factor":.65,"duration_minutes":60}],
            "training_history":{"weeks":weeks,"latest_known_minutes":240,"complete_weeks":4,
                "observed_sessions":[{"id":f"measured-{i}","date":(anchor-timedelta(days=i)).isoformat(),
                                      "duration_minutes":60,"intensity_factor":.94 if i in (3,10) else .65,
                                      "tss":60/60*(.94 if i in (3,10) else .65)**2*100}
                                     for i in (0,3,7,10,14,17,21,24)]}}


class GoalTests(unittest.TestCase):
    def test_dates_and_goal_types_never_automatically_escalate(self):
        for goaltype in ("general","ftp","endurance","event","weight"):
            for target in ("2039-01-01","2040-05-03","2040-05-22","2040-12-31"):
                choice=resolve({"type":goaltype,"target_date":target},as_of="2040-05-01")
                self.assertEqual(choice["protocol"],"auto")
                self.assertIsNone(choice["phase"])
        self.assertEqual(phase_for({"target_date":"2039-01-01"},"2040-05-01")["target_status"],"expired")

    def test_saved_preference_and_explicit_override(self):
        goal={"preferred_protocol":"sweet_spot"}
        self.assertEqual(resolve(goal,as_of="2040-05-01")["protocol"],"sweet_spot")
        self.assertEqual(resolve(goal,"threshold","2040-05-01")["basis"],"explicit_request")

    def test_bad_preferences_and_removed_misleading_names_rejected(self):
        for goal in ({"availability":{"mon":60}},{"availability":{"1":True}},
                     {"max_weekly_increase_pct":50},{"max_session_minutes":10},
                     {"weekly_sessions":True},{"preferred_protocol":"polarized"}):
            with self.subTest(goal=goal),self.assertRaises(ValueError):
                validate_goal(goal)

    def test_preferences_round_trip_without_personal_defaults(self):
        svc=Service(":memory:")
        self.addCleanup(svc.store.close)
        goal={"type":"endurance","weekly_hours":4,"weekly_sessions":3,"availability":{"1":45,"3":60,"6":120},
              "max_session_minutes":90,"max_weekly_increase_pct":0,"preferred_protocol":"sweet_spot"}
        stored=svc.call("set_goal",{"goal":goal})["goal"]
        self.assertTrue(goal.items() <= stored.items())
        self.assertEqual(svc.call("get_goal",{})["goal"],stored)

    def test_old_nullable_goal_records_are_accepted(self):
        plan=recommend(clean_analysis(),goal={"id":"current","set_on":"2040-01-01",
                       "type":"general","weekly_sessions":None,"weekly_hours":None})
        self.assertEqual(len(plan["week_plan"]),7)


class PlanningTests(unittest.TestCase):
    def test_all_templates_have_fixed_work_and_bounded_steps(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                plan=recommend(clean_analysis(),protocol=protocol,goal={"weekly_hours":4.4})
                self.assertEqual(len(plan["week_plan"]),7)
                for row in plan["week_plan"]:
                    self.assertEqual(row["duration_minutes"],sum(s["duration_minutes"] for s in row["steps"]))
                    if row["kind"] in ("quality","tempo","threshold"):
                        blocks=ENTRY_WORKOUT_BLOCKS if row["dose"]=="entry" else WORKOUT_BLOCKS
                        expected=[b[1] for b in blocks[row["kind"]] if b[0]=="effort"]
                        actual=[s["duration_minutes"] for s in row["steps"] if s["label"]=="effort"]
                        self.assertEqual(actual,expected)
                self.assertLessEqual(plan["planned_tss_proxy_range"][1],plan["planning_limits"]["weekly_tss_proxy_cap"]+.01)
                self.assertLessEqual(plan["planned_minutes"],264)

    def test_quality_requires_fresh_comparable_health_and_history(self):
        for change in ("stale","missing_history","missing_ftp","no_reference"):
            a=clean_analysis()
            if change=="stale": a["data_age_days"]=1
            if change=="missing_history": a["training_history"]={}
            if change=="missing_ftp": a["ftp_w"]=None
            if change=="no_reference": a["dimensions"]={}
            plan=recommend(a,protocol="threshold")
            self.assertFalse(any(w["kind"] in ("quality","tempo","threshold") for w in plan["week_plan"]),change)
            self.assertTrue(plan["downgraded_reason"],change)

    def test_weekday_availability_session_cap_and_count_are_hard_constraints(self):
        a=clean_analysis()
        availability={"1":35,"3":70,"6":100}
        plan=recommend(a,goal={"availability":availability,"weekly_hours":5,
                               "weekly_sessions":2,"max_session_minutes":60})
        self.assertLessEqual(plan["sessions"],2)
        for row in plan["week_plan"]:
            cap=min(60,availability.get(str(date.fromisoformat(row["date"]).isoweekday()),0))
            self.assertLessEqual(row["duration_minutes"],cap)
        self.assertGreater(plan["unmet_target_minutes"],0)

    def test_short_budget_never_overruns_or_scales_intervals(self):
        plan=recommend(clean_analysis(),protocol="threshold",
                       goal={"weekly_hours":.5,"weekly_sessions":7})
        self.assertEqual(plan["sessions"],1)
        self.assertLessEqual(plan["planned_minutes"],30)
        self.assertEqual(plan["quality_work_minutes"],0)

    def test_no_available_time_produces_rest_and_unmet_target(self):
        plan=recommend(clean_analysis(),goal={"availability":{},"weekly_hours":2})
        self.assertEqual(plan["sessions"],0)
        self.assertEqual(plan["unmet_target_minutes"],120)

    def test_isolated_caution_keeps_session_limit_without_blanket_deload(self):
        a=clean_analysis()
        a["caution_flags"]=["sleep_hours"]
        plan=recommend(a,protocol="threshold",goal={"weekly_sessions":1})
        self.assertFalse(plan["planning_limits"]["recovery_adjustment"]["applied"])
        self.assertLessEqual(plan["sessions"],1)
        self.assertEqual(plan["quality_work_minutes"],0)

    def test_quality_spacing_from_recorded_hard_ride(self):
        a=clean_analysis()
        a["activities"][0]["intensity_factor"]=.95
        plan=recommend(a,protocol="threshold")
        for row in plan["week_plan"]:
            if row["kind"]=="threshold":
                self.assertGreaterEqual((date.fromisoformat(row["date"])-date.fromisoformat(a["as_of"])).days,2)

    def test_latest_low_volume_week_cannot_be_overruled_by_high_goal(self):
        a=clean_analysis()
        a["training_history"]["weeks"][0].update(minutes=60,tss=40)
        plan=recommend(a,goal={"weekly_hours":12})
        self.assertLessEqual(plan["planned_minutes"],66)
        self.assertLessEqual(plan["planned_tss_proxy_range"][1],44.01)

    def test_undefined_or_stale_ctl_atl_does_not_prescribe_intensity(self):
        a=clean_analysis()
        normal=recommend(a,protocol="threshold")
        a["load_model"]={"date":"2040-01-01","ctl":10,"atl":100}
        changed=recommend(a,protocol="threshold")
        self.assertEqual(normal["week_plan"],changed["week_plan"])
        self.assertFalse(changed["rationale"]["load_model_used_for_prescription"])
        self.assertGreater(changed["rationale"]["load_model_age_days"],0)

    def test_cold_start_is_explicitly_provisional_and_capped(self):
        a=clean_analysis()
        a["training_history"]={}
        plan=recommend(a,goal={"weekly_hours":10,"weekly_sessions":7})
        self.assertLessEqual(plan["planned_minutes"],90)
        self.assertEqual(plan["planning_limits"]["cap_basis"],"no_measured_history_starter")
        self.assertEqual(plan["quality_work_minutes"],0)

    def test_missing_complete_load_weeks_does_not_erase_measured_quality_history(self):
        a=clean_analysis()
        for week in a["training_history"]["weeks"][1:]:
            week["tss"]=None
        plan=recommend(a,protocol="threshold")
        self.assertGreater(plan["quality_work_minutes"],0)
        self.assertFalse(plan["quality_assessment"]["history"]["complete_weeks_required"])

    def test_constraints_hold_across_small_and_large_budgets(self):
        for protocol in PROTOCOLS:
            for hours in (.25,.5,1,3,10):
                for sessions in (1,3,7):
                    with self.subTest(protocol=protocol,hours=hours,sessions=sessions):
                        goal={"weekly_hours":hours,"weekly_sessions":sessions,
                              "availability":{"1":20,"2":25,"3":47,"4":52,"5":66,"6":120,"7":0},
                              "max_session_minutes":90}
                        plan=recommend(clean_analysis(),goal=goal,protocol=protocol)
                        self.assertLessEqual(plan["planned_minutes"],int(hours*60))
                        self.assertLessEqual(plan["sessions"],sessions)
                        self.assertLessEqual(plan["planned_tss_proxy_range"][1],220.01)
                        for row in plan["week_plan"]:
                            cap=min(90,goal["availability"][str(date.fromisoformat(row["date"]).isoweekday())])
                            self.assertLessEqual(row["duration_minutes"],cap)
                            self.assertEqual(row["duration_minutes"],sum(step["duration_minutes"] for step in row["steps"]))
                            self.assertTrue(all(step["duration_minutes"]>0 for step in row["steps"]))

    def test_smaller_fixed_dose_preserves_low_intensity_time_in_short_week(self):
        a=clean_analysis()
        for week in a["training_history"]["weeks"]:
            week.update(minutes=90,tss=120)
        plan=recommend(a,protocol="threshold",goal={"weekly_hours":1.65,"weekly_sessions":3})
        self.assertEqual(plan["quality_work_minutes"],16)
        self.assertEqual(plan["sessions"],3)
        self.assertLessEqual(plan["planned_minutes"],99)
        self.assertIn("quality_dose_reduced_to_fit_constraints",plan["constraint_reasons"])
        self.assertLessEqual(plan["planned_intensity"]["work_fraction"],.25)

    def test_configured_endurance_cap_is_not_overridden_by_old_template(self):
        a=clean_analysis()
        for week in a["training_history"]["weeks"]:
            week.update(minutes=1400,tss=1500)
        for session in a["training_history"]["observed_sessions"]:
            session["duration_minutes"]=240
            session["tss"]=4*session["intensity_factor"]**2*100
        plan=recommend(a,protocol="conservative",goal={"weekly_hours":20,"weekly_sessions":7,"max_session_minutes":240})
        self.assertEqual(plan["planned_minutes"],1200)
        self.assertEqual(plan["unmet_target_minutes"],0)
        self.assertNotIn("template_session_caps",plan["constraint_reasons"])
        self.assertTrue(all(w["duration_minutes"]<=240 for w in plan["week_plan"]))

    def test_quality_evidence_thresholds_report_observed_counts(self):
        a=clean_analysis()
        a["dimensions"]={}
        plan=recommend(a,protocol="threshold")
        gates=plan["planning_limits"]["quality_evidence"]
        self.assertEqual(gates["recovery"]["comparable_fields"],[])
        self.assertEqual(gates["recovery"]["status"],"unavailable_current")
        self.assertEqual(gates["recovery"]["reference_samples_per_field_required"],3)
