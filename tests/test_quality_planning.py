"""Synthetic quality planning cases: missing, abnormal and unverified are distinct."""
from copy import deepcopy
from datetime import date, timedelta
import unittest

from indoor_coach.planning import recommend, QUALITY, WORKOUT_BLOCKS, ENTRY_WORKOUT_BLOCKS
from indoor_coach.projection import human_plan, proposal_summary
from indoor_coach.service import Service
from indoor_coach.training import daily_history, recent_history


DAY = date(2040, 8, 20)
GOAL = {"type":"general","weekly_hours":4,"weekly_sessions":3}


def analysis(level="familiar", fields=("sleep_hours","hrv_ms","resting_hr_bpm")):
    rows=[]
    for age in (2,5,9,12):
        intensity = (.94 if level=="threshold" else .84 if level=="familiar" else .65) if age in (5,12) else .65
        rows.append({"id":f"ride-{age}","date":(DAY-timedelta(days=age)).isoformat(),"source":"UPLOAD",
                     "sport":"VirtualRide","indoor":True,"duration_s":5400,"normalized_power_w":200*intensity})
    history=recent_history(daily_history(rows,DAY.isoformat(),200))
    values={"sleep_hours":8,"hrv_ms":60,"resting_hr_bpm":48}
    return {"as_of":DAY.isoformat(),"ftp_w":200,"caution_flags":[],
            "dimensions":{k:{"current":values[k],"reference":{"sample_count":7,"mean":values[k]},
                             "status":"no_heuristic_flag","delta":0} for k in fields},
            "training_history":history,"activities":[],"load":{"tss_complete":True}}


def quality_rows(plan):
    return [w for w in plan["week_plan"] if w["kind"] in QUALITY]


class QualityEvidenceTests(unittest.TestCase):
    def test_default_auto_uses_history_without_complete_weeks(self):
        a=analysis()
        self.assertEqual(a["training_history"]["complete_weeks"],0)
        p=recommend(a,goal=GOAL)
        self.assertEqual(p["protocol_basis"]["requested_protocol"],"auto")
        self.assertEqual(p["protocol"]["label"],"sweet_spot")
        self.assertEqual(p["quality_work_minutes"],24)
        self.assertEqual(p["quality_assessment"]["blocked_reasons"],[])
        self.assertEqual(len(quality_rows(p)),1)

    def test_one_missing_field_does_not_withdraw_or_reduce_supported_quality(self):
        complete=recommend(analysis(),goal=GOAL)
        missing=recommend(analysis(fields=("sleep_hours","resting_hr_bpm")),goal=GOAL)
        self.assertEqual(complete["week_plan"],missing["week_plan"])
        self.assertEqual(missing["quality_work_minutes"],24)
        self.assertEqual(missing["quality_assessment"]["recovery"]["missing_current_fields"],["hrv_ms"])

    def test_single_comparable_field_keeps_history_based_dose(self):
        p=recommend(analysis(fields=("resting_hr_bpm",)),goal=GOAL)
        self.assertEqual(p["quality_work_minutes"],24)
        self.assertEqual(p["protocol"]["label"],"sweet_spot")
        self.assertEqual(p["protocol"]["dose"],"standard")
        self.assertEqual(p["quality_assessment"]["recovery"]["status"],"limited_current")
        self.assertFalse(p["planning_limits"]["recovery_adjustment"]["applied"])
        self.assertTrue(quality_rows(p)[0]["session_day_recheck"])
        self.assertIsNone(p["downgraded_reason"])

    def test_missing_field_does_not_block_threshold_with_stronger_support(self):
        p=recommend(analysis("threshold",("sleep_hours","resting_hr_bpm")),goal=GOAL)
        self.assertEqual(p["protocol"]["label"],"threshold")
        self.assertEqual(p["quality_work_minutes"],36)
        self.assertEqual(p["quality_assessment"]["history"]["recent_threshold_exposure_days"],2)

    def test_partial_recovery_preserves_supported_threshold_family(self):
        p=recommend(analysis("threshold",("resting_hr_bpm",)),goal=GOAL,protocol="threshold")
        self.assertEqual(p["protocol"]["label"],"threshold")
        self.assertEqual(p["quality_work_minutes"],36)
        self.assertEqual(p["quality_assessment"]["status"],"planned")
        self.assertIsNone(p["downgraded_reason"])

    def test_novel_quality_can_start_small_when_current_recovery_is_supported(self):
        p=recommend(analysis("endurance"),goal=GOAL)
        self.assertEqual(p["quality_work_minutes"],16)
        self.assertEqual(p["protocol"]["label"],"sweet_spot")
        self.assertEqual(p["quality_assessment"]["history"]["recent_subthreshold_exposure_days"],0)

    def test_foundation_can_start_trial_with_partial_current_recovery(self):
        p=recommend(analysis("endurance",("resting_hr_bpm",)),goal=GOAL)
        self.assertEqual(p["quality_work_minutes"],16)
        self.assertEqual(p["quality_assessment"]["history"]["recent_subthreshold_exposure_days"],0)
        self.assertIn("initial_trial_dose_from_training_history",p["quality_assessment"]["notes"])

    def test_all_current_fields_missing_or_stale_remains_withheld_without_volume_penalty(self):
        for a in (analysis(fields=()), {**analysis(),"data_age_days":1}):
            with self.subTest(a=a["dimensions"]):
                p=recommend(a,goal=GOAL)
                self.assertEqual(p["quality_work_minutes"],0)
                self.assertIn("current_recovery_unavailable",p["quality_assessment"]["blocked_reasons"])
                self.assertFalse(p["planning_limits"]["recovery_adjustment"]["applied"])

    def test_current_caution_is_not_treated_like_a_missing_field(self):
        a=analysis();a["caution_flags"]=["resting_hr_bpm"]
        p=recommend(a,goal=GOAL)
        self.assertEqual(p["quality_work_minutes"],24)
        self.assertEqual(p["recovery_assessment"]["state"],"isolated_signal")
        self.assertFalse(p["planning_limits"]["recovery_adjustment"]["applied"])

    def test_conflicting_or_unmatched_sole_field_cannot_establish_recovery(self):
        for mode in ("conflict","unmatched"):
            a=analysis(fields=("resting_hr_bpm",))
            if mode=="conflict":
                a["data_review"]={"issues":[{"code":"source_conflicts","evidence":[{"date":DAY.isoformat(),"fields":["resting_hr_bpm"]}]}]}
            else:
                a["dimensions"]["resting_hr_bpm"]["reference"]["sample_count"]=0
            p=recommend(a,goal=GOAL)
            self.assertEqual(p["quality_work_minutes"],0)

    def test_unrelated_recalled_load_does_not_erase_measured_exposure(self):
        a=analysis()
        a["load"]["tss_includes_estimates"]=True
        p=recommend(a,goal=GOAL)
        self.assertEqual(p["quality_work_minutes"],24)
        self.assertIn("unmeasured_or_partial_load_context",p["quality_assessment"]["notes"])

    def test_explicit_conservative_veto_overrides_auto_capability(self):
        for kwargs in ({"protocol":"conservative"},{"goal":{**GOAL,"preferred_protocol":"conservative"}}):
            p=recommend(analysis("threshold"),**kwargs)
            self.assertEqual(p["quality_work_minutes"],0)
            self.assertEqual(p["quality_assessment"]["status"],"not_requested")

    def test_goal_type_and_deadline_do_not_select_physiological_phase(self):
        protocols=[]
        for goaltype in ("general","ftp","endurance","event","weight"):
            p=recommend(analysis(),goal={**GOAL,"type":goaltype,"target_date":"2040-08-21"})
            protocols.append((p["protocol"]["label"],p["protocol"]["dose"]))
            self.assertIsNone(p["protocol_basis"]["phase"])
        self.assertEqual(len(set(protocols)),1)

    def test_future_short_or_unmeasured_rows_cannot_create_exposure(self):
        svc=Service(":memory:")
        self.addCleanup(svc.store.close)
        rows=[]
        for age in (2,5,9,12):
            rows.append({"id":str(age),"date":(DAY-timedelta(days=age)).isoformat(),"source":"UPLOAD",
                         "sport":"VirtualRide","indoor":True,"duration_s":5400,"normalized_power_w":130})
        for ident,age,extra in (("recalled",1,{"source":"MANUAL","value_provenance":"self_reported"}),
                                ("restricted",3,{"source":"STRAVA"}),("future",-1,{}),("brief",4,{"duration_s":300})):
            rows.append({**rows[0],"id":ident,"date":(DAY-timedelta(days=age)).isoformat(),
                         "normalized_power_w":230,**extra})
        a=analysis("endurance",("resting_hr_bpm",))
        a["training_history"]=recent_history(daily_history(rows,DAY.isoformat(),200))
        p=recommend(a,goal=GOAL)
        self.assertEqual(p["quality_assessment"]["history"]["recent_subthreshold_exposure_days"],0)
        self.assertEqual(p["quality_work_minutes"],16)

    def test_missing_ftp_prevents_power_quality(self):
        a=analysis();a["ftp_w"]=None
        p=recommend(a,goal=GOAL)
        self.assertEqual(p["quality_work_minutes"],0)
        self.assertIn("ftp_missing",p["quality_assessment"]["blocked_reasons"])


class QualitySchedulingTests(unittest.TestCase):
    def test_dense_recent_hard_days_delay_quality_and_respect_rolling_limit(self):
        a=analysis()
        a["activities"]=[{"date":(DAY-timedelta(days=age)).isoformat(),"duration_minutes":50,"intensity_factor":.9}
                         for age in (0,2)]
        p=recommend(a,goal=GOAL)
        q=quality_rows(p)[0]
        qday=date.fromisoformat(q["date"])
        self.assertGreaterEqual((qday-DAY).days,5)
        hard=[date.fromisoformat(d) for d in p["quality_assessment"]["recent_challenging_dates"]]
        self.assertLess(sum(0 <= (qday-d).days <= 6 for d in hard),2)

    def test_no_spaced_slot_explains_withdrawal(self):
        a=analysis()
        a["activities"]=[{"date":DAY.isoformat(),"duration_minutes":50,"intensity_factor":.9}]
        weekday=str((DAY+timedelta(days=1)).isoweekday())
        p=recommend(a,goal={**GOAL,"availability":{weekday:90},"weekly_sessions":1})
        self.assertEqual(p["quality_work_minutes"],0)
        self.assertIn("quality_time_load_or_distribution_limit",p["constraint_reasons"])
        self.assertTrue(p["quality_assessment"]["fit_attempts"])
        self.assertFalse(p["quality_assessment"]["requires_session_day_recheck"])

    def test_small_week_uses_intact_entry_dose_instead_of_all_or_nothing(self):
        p=recommend(analysis("threshold"),goal={**GOAL,"weekly_hours":1.5},protocol="threshold")
        self.assertEqual(p["quality_work_minutes"],16)
        self.assertEqual(p["protocol"]["dose"],"entry")
        self.assertEqual(p["planned_minutes"],90)
        self.assertLessEqual(p["planned_intensity"]["work_fraction"],.25)
        self.assertEqual([s["duration_minutes"] for s in quality_rows(p)[0]["steps"] if s["label"]=="effort"],[8,8])

    def test_work_fraction_and_time_constraints_hold_across_protocols(self):
        for protocol in ("auto","short_intervals","sweet_spot","threshold","conservative"):
            for hours in (.5,1,1.5,3,8):
                for fields in (("sleep_hours","resting_hr_bpm"),("resting_hr_bpm",)):
                    with self.subTest(protocol=protocol,hours=hours,fields=fields):
                        p=recommend(analysis("threshold",fields),goal={**GOAL,"weekly_hours":hours},protocol=protocol)
                        intensity=p["planned_intensity"]
                        self.assertLessEqual(intensity["quality_sessions"],1)
                        self.assertLessEqual(intensity["work_minutes"],p["planned_minutes"]*.25)
                        self.assertEqual(sum(intensity[k] for k in ("work_minutes","low_intensity_minutes","other_minutes")),p["planned_minutes"])
                        self.assertLessEqual(p["planned_minutes"],hours*60)
                        self.assertLessEqual(p["planned_tss_proxy_range"][1],p["planning_limits"]["weekly_tss_proxy_cap"]+.01)
                        for w in quality_rows(p):
                            blocks=ENTRY_WORKOUT_BLOCKS if w["dose"]=="entry" else WORKOUT_BLOCKS
                            self.assertEqual([s["duration_minutes"] for s in w["steps"] if s["label"]=="effort"],
                                             [s[1] for s in blocks[w["kind"]] if s[0]=="effort"])

    def test_human_and_summary_explain_adjustment_without_mislabeling_threshold(self):
        p=recommend(analysis(fields=("resting_hr_bpm",)),goal=GOAL)
        text=human_plan({"plan":p})
        self.assertIn("甜点课",text)
        self.assertNotIn("质量课已调整",text)
        self.assertNotIn("质量课已撤回",text)
        self.assertIn("24 分钟",text)
        self.assertEqual(proposal_summary({"plan":p})["plan"]["planned_intensity"],p["planned_intensity"])
        self.assertEqual(proposal_summary({"plan":p})["plan"]["quality_assessment"],p["quality_assessment"])

    def test_service_default_selection_keeps_saved_goals_and_records(self):
        svc=Service(":memory:")
        self.addCleanup(svc.store.close)
        for age in (2,5,9,12):
            svc.call("import_activities",{"records":[{"id":str(age),"date":(DAY-timedelta(days=age)).isoformat(),
                     "source":"UPLOAD","sport":"VirtualRide","indoor":True,"duration_s":5400,
                     "normalized_power_w":168 if age in (5,12) else 130}]})
        svc.call("import_wellness",{"records":[{"date":(DAY-timedelta(days=age)).isoformat(),
                  "resting_hr_bpm":48,"device":"synthetic-band"} for age in range(8)]})
        svc.call("set_goal",{"goal":GOAL})
        before=deepcopy(svc.store.records("activity"))
        goal=svc.call("get_goal",{})["goal"]
        saved=svc.call("propose_plan",{"as_of":DAY.isoformat(),"ftp":200})
        self.assertEqual(saved["plan"]["quality_work_minutes"],24)
        self.assertEqual(saved["plan"]["protocol"]["label"],"sweet_spot")
        self.assertEqual(svc.call("get_goal",{})["goal"],goal)
        self.assertEqual(svc.store.records("activity"),before)
