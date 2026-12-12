"""Synthetic regressions: initial templates never override confirmed training response."""
from copy import deepcopy
from datetime import date,timedelta
import unittest
from indoor_coach import coaching
from indoor_coach.planning import recommend,workout,_duration
from indoor_coach.projection import human_plan
from indoor_coach.service import Service
from indoor_coach.store import Store
from test_coaching import analysis,report,ride,successful,plan,GOAL,DAY

AS_OF="2040-05-10"

def decision(level=2):
    return coaching.progression([report("2040-05-02","a",level),report("2040-05-09","b",level)],AS_OF,200)

class ProgressionLimitTests(unittest.TestCase):
    def test_progress_beyond_two_levels_keeps_power_and_recovery(self):
        d=decision()
        self.assertEqual(d["decision"],"progress")
        self.assertEqual(d["current_target"]["progression_level"],2)
        self.assertEqual(d["target"]["progression_level"],3)
        p=recommend(analysis(AS_OF),goal=GOAL,coaching=d)
        q=next(w for w in p["week_plan"] if w["kind"]=="tempo")
        self.assertEqual([s["duration_minutes"] for s in q["steps"] if s["label"]=="effort"],[14,14])
        self.assertEqual([s["duration_minutes"] for s in q["steps"] if s["label"]=="recovery"],[4])
        self.assertTrue(all(s["power_w"]==[176,184] for s in q["steps"] if s["label"]=="effort"))
        self.assertTrue(p["coaching_adjustment"]["progression_applied"])

    def test_isolated_signal_maintains_earned_dose_instead_of_resetting(self):
        a=analysis(AS_OF)
        a["caution_flags"]=["resting_hr_bpm"]
        p=recommend(a,goal=GOAL,coaching=decision())
        self.assertEqual(p["quality_work_minutes"],24)
        self.assertEqual(p["protocol"]["progression_level"],2)
        self.assertEqual(p["coaching_adjustment"]["applied_decision"],"repeat")
        self.assertFalse(p["coaching_adjustment"]["progression_applied"])

    def test_completed_threshold_is_not_lost_to_whole_ride_proxy(self):
        rows=[]
        for day,ident in (("2040-05-02","a"),("2040-05-09","b")):
            r=report(day,ident,level=1)
            r["kind"]="threshold"
            r["prescription"]=workout(date.fromisoformat(day),"threshold",200,60,"entry+1")
            rows.append(r)
        d=coaching.progression(rows,AS_OF,200)
        a=analysis(AS_OF)
        for r in a["training_history"]["observed_sessions"]:r["intensity_factor"]=.65
        p=recommend(a,goal=GOAL,coaching=d)
        self.assertEqual(p["quality_assessment"]["history"]["recent_threshold_exposure_days"],0)
        self.assertEqual(p["protocol"]["label"],"threshold")
        self.assertEqual(p["quality_work_minutes"],24)
        self.assertTrue(p["coaching_adjustment"]["progression_applied"])

    def test_confirmed_dose_survives_one_current_metric(self):
        a=analysis(AS_OF)
        a["dimensions"]={"resting_hr_bpm":a["dimensions"]["resting_hr_bpm"]}
        p=recommend(a,goal=GOAL,coaching=decision())
        self.assertEqual(p["quality_work_minutes"],28)
        self.assertTrue(p["coaching_adjustment"]["progression_applied"])

    def test_time_limit_reports_unapplied_progression_and_repeats_current_dose(self):
        p=recommend(analysis(AS_OF),goal={**GOAL,"max_session_minutes":60},coaching=decision(5))
        self.assertEqual(p["protocol"]["progression_level"],5)
        self.assertFalse(p["coaching_adjustment"]["progression_applied"])
        self.assertEqual(p["coaching_adjustment"]["applied_decision"],"repeat")
        self.assertIn("quality_does_not_fit_time_or_recovery_spacing",p["coaching_adjustment"]["not_applied_reasons"])
        self.assertIn("保持已完成剂量",human_plan({"plan":p}))

    def test_familiar_long_quality_is_not_cut_at_template_ninety_minutes(self):
        a=analysis(AS_OF)
        for w in a["training_history"]["weeks"]:w.update(minutes=600,tss=600)
        for r in a["training_history"]["observed_sessions"]:
            r["duration_minutes"]=180
            r["tss"]=3*r["intensity_factor"]**2*100
        target={"protocol":"sweet_spot","dose":"entry","progression_level":20}
        p=recommend(a,goal={**GOAL,"weekly_hours":10},
                    coaching={"decision":"repeat","target":target,"current_target":target,"supporting_sessions":["confirmed"]})
        q=next(w for w in p["week_plan"] if w["kind"]=="tempo")
        self.assertGreaterEqual(q["duration_minutes"],120)
        self.assertEqual(q["progression_level"],20)
        self.assertNotIn("template_session_caps",p["constraint_reasons"])

    def test_initial_work_fraction_does_not_veto_confirmed_progression(self):
        p=recommend(analysis(AS_OF),goal={**GOAL,"weekly_hours":1,"weekly_sessions":1},coaching=decision())
        self.assertEqual(p["quality_work_minutes"],28)
        self.assertGreater(p["planned_intensity"]["work_fraction"],.25)
        self.assertIsNone(p["planned_intensity"]["maximum_work_fraction"])
        self.assertTrue(p["coaching_adjustment"]["progression_applied"])

    def test_incomplete_days_allow_response_supported_growth_without_filling_rest(self):
        a=analysis(AS_OF)
        for w in a["training_history"]["weeks"]:w.update(complete=False,minutes=None,tss=None)
        a["training_history"]["complete_weeks"]=0
        before=deepcopy(a)
        baseline=recommend(a,goal=GOAL)
        grown=recommend(a,goal=GOAL,coaching=decision())
        self.assertEqual(grown["planning_limits"]["weekly_minutes_cap"],int(baseline["planning_limits"]["weekly_minutes_cap"]*1.1))
        self.assertEqual(grown["planning_limits"]["volume_evidence"]["growth_applied_pct"],10)
        self.assertEqual(a,before)
        a["caution_flags"]=["resting_hr_bpm"]
        held=recommend(a,goal=GOAL,coaching=decision())
        self.assertEqual(held["planning_limits"]["volume_evidence"]["growth_applied_pct"],0)

    def test_ftp_change_and_missing_completion_do_not_earn_progression(self):
        rows=[report("2040-05-02","a"),report("2040-05-09","b")]
        self.assertEqual(coaching.progression(rows,AS_OF,220)["decision"],"hold")
        rows[-1]["feedback"]={}
        self.assertEqual(coaching.progression(rows,AS_OF,200)["decision"],"repeat")

    def test_ended_block_feedback_is_used_in_next_initial_plan(self):
        svc=Service(":memory:")
        self.addCleanup(svc.store.close)
        store=svc.store
        coaching.start(store,store.proposal(plan()),DAY)
        for index in range(2):
            block=store.active_coach()
            week=block["weeks"][-1]
            q=next(s for s in week["sessions"] if s["prescription"]["kind"]=="tempo")
            day=q["prescription"]["date"]
            ident=f"completed-{index}"
            store.put_many("activity",[ride(ident,day,q["prescription"]["duration_minutes"])])
            coaching.record(store,q["id"],(date.fromisoformat(day)+timedelta(days=1)).isoformat(),
                            activity_id=ident,feedback=successful(day))
            end=week["end"]
            if index==0:coaching.update(store,analysis(end),end,GOAL,apply=True)
        coaching.end(store,end,"review complete")
        a=analysis(end)
        response=coaching.training_response(store,a,end)
        self.assertEqual(response["confirmed_quality_sessions"],2)
        self.assertEqual(response["decision"],"progress")
        a["training_response"]=response
        p=recommend(a,goal=GOAL)
        self.assertEqual(p["protocol"]["progression_level"],1)
        self.assertEqual(p["quality_work_minutes"],30)
        self.assertTrue(p["coaching_adjustment"]["progression_applied"])
        for age in range(8):
            svc.call("import_wellness",{"records":[{"date":(date.fromisoformat(end)-timedelta(days=age)).isoformat(),
                      "sleep_hours":8,"resting_hr_bpm":48,"hrv_ms":60,"hrv_type":"RMSSD","device":"synthetic"}]})
        proposed=svc.call("propose_plan",{"as_of":end,"ftp":200})
        self.assertEqual(proposed["plan"]["quality_work_minutes"],30)
        self.assertTrue(proposed["plan"]["coaching_adjustment"]["progression_applied"])
        # The service exposes the actual record-derived response even with no active block.
        wired=svc.call("analyze",{"as_of":end,"ftp":200})
        self.assertEqual(wired["training_response"]["confirmed_quality_sessions"],2)
        self.assertIsNone(store.active_coach())
        # Starting/reviewing a fresh block must not reset the just-earned dose.
        coaching.start(store,proposed,end)
        reviewed=svc.call("update_coaching",{"as_of":end,"ftp":200})
        self.assertEqual(reviewed["plan"]["quality_work_minutes"],30)
        self.assertEqual(reviewed["plan"]["protocol"]["progression_level"],1)

    def test_saved_older_draft_without_new_progression_metadata_still_renders(self):
        p=recommend(analysis(),goal=GOAL)
        p["coaching_adjustment"]={"target":{"protocol":"sweet_spot","dose":"standard","progression_level":1},
                                  "applied_progression_level":1}
        self.assertIn("训练草案",human_plan({"plan":p}))

    def test_generalized_levels_reject_invalid_durations(self):
        for dose in ("entry+x","entry+-1"):
            with self.assertRaises(ValueError):_duration("tempo",dose)

if __name__=="__main__":unittest.main()
