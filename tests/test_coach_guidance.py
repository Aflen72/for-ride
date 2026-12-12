"""Guidance changes the advice and presentation, never the stored ICU course."""
from copy import deepcopy
from datetime import date, timedelta
import unittest
from indoor_coach import coach_guidance, icu_calendar
from indoor_coach.projection import project
from test_quality_planning import analysis as quality_analysis, DAY
from test_recovery import persistent


def course(day=None, power=200, minutes=55, ident=501):
    day=day or DAY.isoformat()
    return icu_calendar.normalize({
        "id":ident,"start_date_local":day+"T18:00:00","type":"Ride","category":"WORKOUT",
        "name":"Synthetic threshold","moving_time":minutes*60,
        "workout_doc":{"duration":minutes*60,"steps":[
            {"duration":600,"power":{"value":90,"units":"w"}},
            {"reps":3,"steps":[{"duration":600,"power":{"value":power,"units":"w"}},
                                  {"duration":300,"power":{"value":80,"units":"w"}}]}]}})


def attach(a, courses):
    a=deepcopy(a)
    a["icu_calendar"]={"status":"success","workouts":courses}
    return a


class CoachGuidanceTests(unittest.TestCase):
    def test_repeated_threshold_history_and_current_recovery_support_original_course(self):
        a=attach(quality_analysis("threshold"),[course()])
        g=coach_guidance.build(a)
        self.assertEqual(g["courses"][0]["action"],"keep")
        self.assertIn("按原课执行",g["headline"])
        self.assertEqual(g["courses"][0]["profile"]["work_minutes"],30)

    def test_course_preference_conflict_is_confirmed_without_replacing_course(self):
        a=attach(quality_analysis("threshold"),[course()])
        goal={"preferred_protocol":"conservative"}
        g=coach_guidance.build(a,goal)
        self.assertEqual(g["courses"][0]["action"],"review_preference")
        self.assertIsNone(g["courses"][0]["suggested_workout"])
        self.assertIn("低强度偏好",g["courses"][0]["recommendation"])
        self.assertEqual(goal,{"preferred_protocol":"conservative"})

    def test_missing_one_recovery_field_does_not_remove_familiar_quality(self):
        a=attach(quality_analysis("threshold",fields=("sleep_hours","hrv_ms")),[course()])
        g=coach_guidance.build(a)
        self.assertEqual(g["courses"][0]["action"],"keep")
        self.assertEqual(g["quality_assessment"]["recovery"]["missing_current_fields"],["resting_hr_bpm"])

    def test_isolated_signal_preserves_existing_course_instead_of_entry_template(self):
        a=quality_analysis("threshold")
        a["caution_flags"]=["sleep_hours"]
        a["dimensions"]["sleep_hours"].update(current=6,status="caution",delta=-2)
        original=course()
        a=attach(a,[original])
        before=deepcopy(a)
        g=coach_guidance.build(a)
        c=g["courses"][0]
        self.assertEqual(g["quality_assessment"]["candidates"][0],{"protocol":"threshold","dose":"standard"})
        self.assertEqual(g["quality_assessment_scope"],"new_plan_generation")
        self.assertEqual(c["action"],"keep")
        self.assertIsNone(c["suggested_workout"])
        self.assertEqual(c["execution_steps"],original["workout_doc"]["steps"])
        self.assertIn("30 分钟 @ 200 W",c["recommendation"])
        self.assertIn("首组",g["execution_check"])
        self.assertEqual(a,before)
        self.assertFalse(g["remote_courses_changed"])
        rendered="\\n".join(coach_guidance.human(g))
        self.assertIn("3 组",rendered)
        self.assertIn("功率 200 W",rendered)
        self.assertNotIn("2×8",rendered)

    def test_no_whole_ride_threshold_exposure_does_not_cap_existing_intervals(self):
        a=attach(quality_analysis("familiar"),[course()])
        g=coach_guidance.build(a)
        self.assertEqual(g["quality_assessment"]["history"]["recent_threshold_exposure_days"],0)
        self.assertEqual(g["quality_assessment"]["candidates"][0]["protocol"],"sweet_spot")
        self.assertEqual(g["courses"][0]["action"],"keep")
        self.assertIsNone(g["courses"][0]["suggested_workout"])

    def test_missing_history_is_not_a_reason_to_replace_existing_course(self):
        a=quality_analysis()
        a["training_history"]={}
        g=coach_guidance.build(attach(a,[course()]))
        self.assertIn("measured_training_foundation_insufficient",g["quality_assessment"]["blocked_reasons"])
        self.assertEqual(g["courses"][0]["action"],"keep")
        self.assertIsNone(g["courses"][0]["suggested_workout"])

    def test_missing_current_recovery_requests_checkin_without_inventing_fatigue(self):
        a=attach(quality_analysis(fields=()),[course()])
        g=coach_guidance.build(a)
        self.assertEqual(g["courses"][0]["action"],"check_in")
        self.assertIsNone(g["courses"][0]["suggested_workout"])

    def test_persistent_recovery_concern_adjusts_near_course_and_rechecks_future(self):
        future=(DAY+timedelta(days=3)).isoformat()
        a=attach(persistent(),[course(),course(day=future,ident=502)])
        g=coach_guidance.build(a)
        self.assertEqual(g["quality_assessment"]["recovery"]["decision"]["state"],"persistent_corroboration")
        self.assertEqual(g["courses"][0]["action"],"easy")
        self.assertEqual(g["courses"][0]["suggested_workout"]["kind"],"easy")
        self.assertEqual(g["courses"][1]["action"],"keep")
        self.assertEqual(g["courses"][1]["recheck_on"],future)

    def test_unparsed_interval_requires_structure_check_not_replacement(self):
        c=course()
        c["workout_doc"]["steps"][1]["steps"][0]["until_lap_press"]=True
        g=coach_guidance.build(attach(quality_analysis(),[c]))
        self.assertEqual(g["courses"][0]["action"],"review_structure")
        self.assertIsNone(g["courses"][0]["suggested_workout"])

    def test_todays_isolated_signal_does_not_cancel_future_course(self):
        a=quality_analysis("threshold")
        a["caution_flags"]=["sleep_hours"]
        a["dimensions"]["sleep_hours"].update(current=6,status="caution",delta=-2)
        future=(DAY+timedelta(days=3)).isoformat()
        g=coach_guidance.build(attach(a,[course(day=future)]))
        self.assertEqual(g["courses"][0]["action"],"keep")
        self.assertEqual(g["courses"][0]["recheck_on"],future)

    def test_current_symptoms_have_direct_rest_advice_not_a_warmup_instruction(self):
        a=quality_analysis("threshold")
        a["subjective_recovery"]={"date":DAY.isoformat(),"status":"caution","reports":[{"recovery":"not_recovered","limiter":"illness"}]}
        g=coach_guidance.build(attach(a,[course()]))
        self.assertEqual(g["courses"][0]["action"],"rest")
        self.assertIn("休息",g["headline"])
        self.assertNotIn("热身",g["execution_check"])

    def test_future_endurance_inside_observed_duration_is_kept(self):
        a=quality_analysis("threshold")
        day=(DAY+timedelta(days=4)).isoformat()
        c=course(day=day,power=130,minutes=80)
        c["workout_doc"]["steps"]=[{"duration":4800,"power":{"value":130,"units":"w"}}]
        g=coach_guidance.build(attach(a,[c]))
        self.assertEqual(g["courses"][0]["action"],"keep")
        self.assertIn("按原计划完成耐力骑",g["courses"][0]["recommendation"])

    def test_nested_ranges_preserve_time_and_watts_and_unknown_timing_is_not_zero(self):
        c=course()
        c["workout_doc"]["steps"]=[{"reps":2,"steps":[
            {"duration":600,"power":{"start":90,"end":95,"units":"%ftp"}},
            {"duration":180,"power":{"value":100,"units":"w"}}]}]
        p=coach_guidance.course_profile(c,200)
        self.assertEqual(p["work_minutes"],20)
        self.assertEqual(p["work_power_w"],[180,190])
        c["workout_doc"]["steps"][0]["steps"][0]["until_lap_press"]=True
        p=coach_guidance.course_profile(c,200)
        self.assertIn("step_duration",p["unknown"])

    def test_non_cycling_course_is_not_replaced_with_a_ride(self):
        c=course()
        c["sport"]="Run"
        g=coach_guidance.build(attach(quality_analysis("threshold"),[c]))
        self.assertEqual(g["courses"][0]["action"],"outside_scope")
        self.assertIsNone(g["courses"][0]["suggested_workout"])

    def test_platform_pairing_is_reviewed_without_repeat_or_progression_credit(self):
        c=course()
        c["paired_activity_id"]="synthetic-ride"
        g=coach_guidance.build(attach(quality_analysis("threshold"),[c]))
        self.assertEqual(g["courses"][0]["action"],"review_completed")
        self.assertIsNone(g["courses"][0]["suggested_workout"])

    def test_report_leads_with_action_and_keeps_diagnostics_out_of_prose(self):
        a=attach(quality_analysis("threshold"),[course()])
        a["coach_guidance"]=coach_guidance.build(a)
        a["recovery_assessment"]=a["coach_guidance"]["quality_assessment"]["recovery"]["decision"]
        report=project("analyze",a,"human")["text"]
        self.assertLess(report.index("教练建议"),report.index("恢复指标"))
        self.assertIn("按原课执行",report)
        for phrase in ("不是诊断","不等于","不能据此","证据与限制","边界","产品启发式"):
            self.assertNotIn(phrase,report)
        full=project("analyze",a,"full")
        self.assertIn("heuristics",full["recovery_assessment"])
        self.assertIn("quality_assessment",full["coach_guidance"])
