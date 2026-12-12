"""Synthetic integration regressions: ICU completion must survive missing local blocks."""
from copy import deepcopy
from datetime import date,timedelta
import os
import unittest
from unittest.mock import patch
from indoor_coach import course_history,coaching,icu_calendar
from indoor_coach.service import Service
from indoor_coach.planning import recommend
from test_coaching import analysis,GOAL

DAY="2040-05-02"
AS_OF="2040-05-10"
FTP=240

def course(ident=101,day=DAY,activity="ride-1"):
    steps=[{"duration":480,"power":{"value":120,"units":"w"}}]
    for i in range(3):
        steps.append({"duration":480,"power":{"value":250,"units":"w"},"intensity":"interval"})
        if i<2:steps.append({"duration":240,"power":{"value":120,"units":"w"},"intensity":"recovery"})
    steps.append({"duration":300,"power":{"value":100,"units":"w"},"cooldown":True})
    return {"event_id":ident,"date":day,"name":"Synthetic intervals","sport":"Ride",
            "duration_s":2700,"paired_activity_id":activity,
            "workout_doc":{"ftp":FTP,"steps":steps}}

def activity(ident="ride-1",day=DAY,seconds=2700):
    return {"id":ident,"date":day,"source":"UPLOAD","sport":"Ride","indoor":True,
            "duration_s":seconds,"normalized_power_w":195,"avg_power_w":160,"avg_hr_bpm":130}

def stream(c,ident=None,offset=0):
    p=course_history.prescription(c,FTP);watts=[60]*offset
    for s in p["steps"]:
        watts.extend([s["power_w"][0]]*int(s["duration_minutes"]*60))
    watts.append(watts[-1])
    return {"id":ident or c["paired_activity_id"],"date":c["date"],"sampling":"native",
            "streams":{"time":list(range(len(watts))),"watts":watts}}

class CourseHistoryTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{"INTERVALS_API_KEY":"synthetic-course-key","INTERVALS_ATHLETE_ID":"0"})
        self.env.start();self.addCleanup(self.env.stop)
        self.s=Service(":memory:");self.addCleanup(self.s.store.close)
        self.c=course()
        self.calendar([self.c])
        self.s.store.put_many("activity",[activity()])
        self.s.store.put_many("activity_stream",[stream(self.c)])

    def calendar(self,rows):
        self.s.store.put_many("icu_calendar",[{"id":icu_calendar._scope(),
            "snapshot":{"window":{"oldest":"2040-04-01","newest":"2040-05-20"},"workouts":rows},
            "last_attempt":{"status":"success"}}])

    def history(self,as_of=AS_OF):
        return course_history.build(self.s.store,as_of,FTP)

    def response(self):
        return coaching.training_response(self.s.store,{"ftp_w":FTP,"course_execution":self.history()},AS_OF)

    def test_paired_native_completion_without_local_block_or_rpe(self):
        h=self.history();r=h["sessions"][0]
        self.assertIsNone(self.s.store.active_coach())
        self.assertEqual(h["verified_quality_sessions"],1)
        self.assertEqual(r["completion_basis"],"native_work_bouts")
        self.assertEqual([b["mean_power_w"] for b in r["interval_execution"]["blocks"]],[250,250,250])
        self.assertEqual(r["feedback"],{})
        d=self.response()
        self.assertEqual(d["decision"],"repeat")
        self.assertEqual(d["confirmed_quality_sessions"],1)
        self.assertNotIn("work_completed",d["questions"])
        self.assertEqual([s["duration_minutes"] for s in d["target"]["prescription"]["steps"] if s["label"]=="effort"],[8,8,8])

    def test_pair_alone_and_old_stream_do_not_prove_completion(self):
        self.s.store.put_many("activity_stream",[{**stream(self.c),"sampling":"downsampled"}])
        h=self.history()
        self.assertEqual(h["verified_quality_sessions"],0)
        self.assertEqual(h["pending_stream_ids"],["ride-1"])
        self.c["paired_activity_id"]=None;self.calendar([self.c])
        self.assertEqual(self.history()["sessions"][0]["status"],"unconfirmed")

    def test_shifted_recording_needs_confirmed_anchor(self):
        self.s.store.put_many("activity",[activity(seconds=2760)])
        self.s.store.put_many("activity_stream",[stream(self.c,offset=60)])
        r=self.history()["sessions"][0]
        self.assertEqual(r["interval_execution"]["reason"],"course_start_alignment_unverified")
        self.s.call("record_course_feedback",{"event_id":101,"as_of":AS_OF,"outcome":"completed",
            "activity_id":"ride-1","feedback":{"workout_start_s":60}})
        self.assertEqual(self.history()["sessions"][0]["interval_execution"]["status"],"on_target")

    def test_support_fluctuations_do_not_erase_valid_work(self):
        raw=stream(self.c)
        # Recovery averages target but many individual points leave its band.
        raw["streams"]["watts"][960:1200]=[100,140]*120
        self.s.store.put_many("activity_stream",[raw])
        self.assertEqual(self.history()["verified_quality_sessions"],1)

    def test_underpowered_bout_is_not_mislabelled_completed_or_fatigued(self):
        raw=stream(self.c);raw["streams"]["watts"][1200:1680]=[160]*480
        self.s.store.put_many("activity_stream",[raw])
        r=self.history()["sessions"][0]
        self.assertEqual(r["status"],"attempted")
        self.assertEqual(r["interval_execution"]["status"],"off_target")
        self.assertEqual(r["feedback"],{})

    def test_gap_wrong_date_and_future_ride_cannot_establish_completion(self):
        raw=stream(self.c)
        raw["streams"]["time"]=raw["streams"]["time"][:500]+raw["streams"]["time"][800:]
        raw["streams"]["watts"]=raw["streams"]["watts"][:500]+raw["streams"]["watts"][800:]
        self.s.store.put_many("activity_stream",[raw])
        self.assertEqual(self.history()["verified_quality_sessions"],0)
        self.s.store.put_many("activity_stream",[{**stream(self.c),"date":"2040-05-03"}])
        self.assertEqual(self.history()["sessions"][0]["interval_execution"]["reason"],"stream_activity_date_mismatch")
        self.assertEqual(self.history("2040-05-01")["sessions"],[])

    def test_nested_steps_preserve_execution_order_and_stored_absolute_power(self):
        c=course();c["workout_doc"]["steps"]=[{"reps":3,"steps":[
            {"duration":480,"power":{"value":100,"units":"%ftp"}},
            {"duration":240,"power":{"value":50,"units":"%ftp"}}]}]
        p=course_history.prescription(c,300)
        self.assertEqual([s["power_w"][0] for s in p["steps"]],[240,120]*3)
        self.assertEqual([s["duration_minutes"] for s in p["steps"]],[8,4]*3)

    def test_duplicate_pair_counted_once(self):
        other=course(102)
        self.calendar([self.c,other])
        self.assertEqual(self.history()["verified_quality_sessions"],1)
        self.assertEqual(self.response()["confirmed_quality_sessions"],1)

    def test_substitution_does_not_erase_completed_dose_or_invent_feedback(self):
        other=course(102,"2040-05-09",None)
        self.calendar([self.c,other,course(103,"2040-05-11",None)])
        self.s.store.put_many("activity",[activity("replacement","2040-05-09",900)])
        before=self.s.store.records("activity")
        self.s.call("record_course_feedback",{"event_id":102,"as_of":AS_OF,"outcome":"substituted",
            "activity_id":"replacement","feedback":{"difficulty":"too_hard","notes":"Switched to another route."}})
        self.assertEqual(self.s.store.records("activity"),before)
        d=self.response()
        self.assertEqual(d["confirmed_quality_sessions"],1)
        self.assertEqual(d["decision"],"repeat")
        self.assertEqual(d["reason"],"recent_execution_difficulty_preserve_completed_dose")
        self.assertEqual(d["recent_execution_feedback"]["status"],"substituted")
        self.assertNotIn("rpe",d["recent_execution_feedback"]["feedback"])
        old=self.history("2040-05-09")
        self.assertEqual(next(r for r in old["sessions"] if r["event_id"]==102)["status"],"unconfirmed")

    def test_new_plan_reuses_completed_absolute_dose_instead_of_entry_template(self):
        a=analysis(AS_OF);a["ftp_w"]=FTP;a["training_response"]=self.response()
        p=recommend(a,goal=GOAL)
        work=[s for w in p["week_plan"] for s in w["steps"] if s["label"]=="effort"]
        self.assertEqual([s["duration_minutes"] for s in work],[8,8,8])
        self.assertEqual([s["power_w"] for s in work],[[250,250]]*3)
        self.assertEqual(p["coaching_adjustment"]["applied_decision"],"repeat")
        self.assertIn("3×8",p["protocol"]["description"])
        self.assertNotIn("3×12",p["protocol"]["description"])

    def test_two_tolerated_recorded_courses_progress_one_dimension(self):
        other=course(102,"2040-05-07","ride-2")
        self.calendar([self.c,other])
        self.s.store.put_many("activity",[activity("ride-2","2040-05-07")])
        self.s.store.put_many("activity_stream",[stream(other)])
        for c,day in ((self.c,"2040-05-03"),(other,"2040-05-08")):
            self.s.call("record_course_feedback",{"event_id":c["event_id"],"as_of":day,"outcome":"completed",
                "feedback":{"difficulty":"about_right","rpe":7,"recovery":"recovered","recovery_date":day}})
        d=self.response();self.assertEqual(d["decision"],"progress")
        a=analysis(AS_OF);a["ftp_w"]=FTP;a["training_response"]=d
        p=recommend(a,goal=GOAL)
        q=next(w for w in p["week_plan"] if w["kind"]=="threshold")
        self.assertEqual([s["duration_minutes"] for s in q["steps"] if s["label"]=="effort"],[10,10,10])
        self.assertEqual([s["power_w"] for s in q["steps"] if s["label"]=="effort"],[[250,250]]*3)
        self.assertEqual([s["duration_minutes"] for s in q["steps"] if s["label"]=="recovery"],[4,4])
        self.assertTrue(p["coaching_adjustment"]["progression_applied"])

    def test_trends_analysis_and_human_review_expose_same_completed_history(self):
        args={"as_of":AS_OF,"ftp":FTP}
        before=self.s.store.records("activity")
        for tool in ("analyze","analyze_trends","coach_review"):
            r=self.s.call(tool,args)
            self.assertEqual(r["course_execution"]["verified_quality_sessions"],1)
            self.assertEqual(r["training_response"]["confirmed_quality_sessions"],1)
        human=self.s.call("coach_review",{**args,"detail":"human"})["text"]
        self.assertIn("已完成 3×8 分钟 @250 W",human)
        self.assertEqual(self.s.store.records("activity"),before)

    def test_context_separates_preceding_sleep_from_next_day_recovery(self):
        self.s.store.save_wellness([{"date":DAY,"sleep_hours":5,"device":"synthetic"},
            {"date":"2040-05-03","sleep_hours":8,"device":"synthetic"}],"manual")
        r=self.history()["sessions"][0]
        self.assertEqual(r["context"]["training_day"]["sleep_hours"],5)
        self.assertEqual(r["context"]["next_wake_day"]["sleep_hours"],8)
        self.assertNotIn("next_wake_day",self.history(DAY)["sessions"][0]["context"])

    def test_account_scope_does_not_share_course_feedback(self):
        with patch.dict(os.environ,{"INTERVALS_API_KEY":"different-synthetic-account"}):
            self.assertEqual(self.history()["sessions"],[])

    def test_brief_overshoots_do_not_erase_completed_dose(self):
        raw=stream(self.c)
        raw["streams"]["watts"][1920:2400]=[242,242,242,275]*120
        self.s.store.put_many("activity_stream",[raw])
        r=self.history()["sessions"][0]
        self.assertEqual(r["status"],"completed")
        last=r["interval_execution"]["blocks"][-1]
        self.assertEqual(last["power_control_status"],"off_target")
        self.assertTrue(last["completion_verified"])
        self.assertEqual(last["at_or_above_lower_fraction"],1)

    def test_bursts_cannot_compensate_for_long_underpowered_work(self):
        raw=stream(self.c)
        raw["streams"]["watts"][1920:2400]=[200,300]*240
        self.s.store.put_many("activity_stream",[raw])
        r=self.history()["sessions"][0]
        self.assertEqual(r["status"],"attempted")
        last=r["interval_execution"]["blocks"][-1]
        self.assertEqual(last["mean_power_w"],250)
        self.assertFalse(last["completion_verified"])

    def test_prepare_fetches_missing_native_stream_but_cached_analysis_does_not(self):
        from unittest.mock import Mock
        self.s.store.put_many("activity_stream",[{**stream(self.c),"sampling":"downsampled"}])
        client=Mock()
        client.activities.return_value=[activity()]
        client.wellness.return_value=[]
        client.load_model.return_value=[]
        client.athlete_profile.return_value={}
        client.streams.return_value=stream(self.c)
        with patch("indoor_coach.service.ICUClient.from_env",return_value=client), patch.object(icu_calendar,"fetch"):
            cached=self.s.call("analyze",{"as_of":AS_OF,"ftp":FTP})
            client.streams.assert_not_called()
            self.assertEqual(cached["course_execution"]["pending_stream_ids"],["ride-1"])
            result=self.s.call("prepare_analysis",{"as_of":AS_OF,"ftp":FTP,"refresh":True})
            client.streams.assert_called_once_with("ride-1")
            self.assertEqual(result["course_execution"]["verified_quality_sessions"],1)
            self.assertEqual(result["course_stream_sync"]["stored"],["ride-1"])

    def test_stream_fetch_failure_keeps_explicit_pending_evidence(self):
        from unittest.mock import Mock
        from indoor_coach.icu import ICUError
        self.s.store.put_many("activity_stream",[{**stream(self.c),"sampling":"downsampled"}])
        client=Mock()
        client.activities.return_value=[activity()]
        client.wellness.return_value=[]
        client.load_model.return_value=[]
        client.athlete_profile.return_value={}
        client.streams.side_effect=ICUError("synthetic unavailable",reason="transport_error")
        with patch("indoor_coach.service.ICUClient.from_env",return_value=client), patch.object(icu_calendar,"fetch"):
            result=self.s.call("prepare_analysis",{"as_of":AS_OF,"ftp":FTP,"refresh":True})
        self.assertEqual(result["course_execution"]["verified_quality_sessions"],0)
        self.assertEqual(result["course_execution"]["pending_stream_ids"],["ride-1"])
        self.assertEqual(result["course_stream_sync"]["failed"],[{"id":"ride-1","reason":"transport_error"}])

    def test_future_only_calendar_refresh_preserves_past_completed_course(self):
        from unittest.mock import Mock
        client=Mock();client.planned_workouts.return_value=[]
        with patch("indoor_coach.icu_calendar.ICUClient.from_env",return_value=client):
            current=icu_calendar.fetch(self.s.store,"2040-05-11","2040-05-17")
        self.assertEqual(current["workout_count"],0)
        self.assertEqual(self.history()["verified_quality_sessions"],1)
        self.s.call("record_course_feedback",{"event_id":101,"as_of":AS_OF,
                    "outcome":"completed","feedback":{"difficulty":"about_right"}})
        self.assertEqual(self.response()["confirmed_quality_sessions"],1)

    def test_refreshed_same_window_does_not_keep_removed_course(self):
        from unittest.mock import Mock
        client=Mock();client.planned_workouts.return_value=[]
        with patch("indoor_coach.icu_calendar.ICUClient.from_env",return_value=client):
            icu_calendar.fetch(self.s.store,"2040-05-01","2040-05-03")
        self.assertEqual(self.history()["verified_quality_sessions"],0)

    def test_next_day_recovery_update_keeps_earlier_rpe_without_time_leakage(self):
        self.s.call("record_course_feedback",{"event_id":101,"as_of":DAY,"outcome":"completed",
                    "feedback":{"rpe":7,"difficulty":"about_right"}})
        self.s.call("record_course_feedback",{"event_id":101,"as_of":"2040-05-03","outcome":"completed",
                    "feedback":{"recovery":"recovered","recovery_date":"2040-05-03"}})
        latest=self.history()["sessions"][0]["feedback"]
        self.assertEqual(latest["rpe"],7)
        self.assertEqual(latest["difficulty"],"about_right")
        self.assertEqual(latest["recovery"],"recovered")
        prior=self.history(DAY)["sessions"][0]["feedback"]
        self.assertNotIn("recovery",prior)
        self.assertEqual(prior["rpe"],7)
