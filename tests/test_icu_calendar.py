"""Synthetic read-only calendar integration; no account or personal goal fixtures."""
from copy import deepcopy
import io
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from indoor_coach import coaching, icu_calendar
from indoor_coach.icu import ICUClient, ICUError
from indoor_coach.service import Service
from indoor_coach.projection import safe_proposal
from test_coaching import plan as coaching_plan

DAY = "2040-05-01"
END = "2040-05-08"


def event(ident=101, day="2040-05-02", **changes):
    return {"id":ident, "start_date_local":day+"T18:30:00", "category":"WORKOUT",
            "type":"Ride", "name":"Synthetic intervals", "description":"Athlete's course text",
            "moving_time":3600, "icu_training_load":55, "paired_activity_id":None,
            "workout_doc":{"duration":3600, "ftp":200, "target":"POWER", "steps":[
                {"duration":600, "ramp":True, "power":{"start":40,"end":60,"units":"%ftp"},
                 "_power":{"start":80,"end":120}},
                {"reps":3, "steps":[
                    {"duration":300,"power":{"value":90,"units":"%ftp"},"_power":{"value":180}},
                    {"duration":120,"power":{"value":50,"units":"%ftp"},"_power":{"value":100}}]}]},
            "athlete_email":"PRIVATE_NOT_NEEDED", **changes}


class CalendarTransportTests(unittest.TestCase):
    def test_only_get_with_category_and_native_resolved_structure(self):
        client=ICUClient("synthetic-secret")
        client._opener=MagicMock()
        raw=event()
        client._opener.open.return_value=io.BytesIO(json.dumps([raw]).encode())
        rows=client.planned_workouts(DAY,END)
        request=client._opener.open.call_args.args[0]
        self.assertEqual(request.method,"GET")
        self.assertIsNone(request.data)
        self.assertIn("category=WORKOUT",request.full_url)
        self.assertIn("resolve=true",request.full_url)
        normalized=icu_calendar.normalize(rows[0])
        self.assertEqual(normalized["workout_doc"]["steps"],raw["workout_doc"]["steps"])
        self.assertNotIn("athlete_email",json.dumps(normalized))
        self.assertNotIn("PRIVATE_NOT_NEEDED",json.dumps(normalized))

    def test_text_only_course_has_no_invented_structure(self):
        result=icu_calendar.normalize(event(workout_doc=None,moving_time=None))
        self.assertEqual(result["structure_status"],"text_only")
        self.assertEqual(result["workout_doc"]["steps"],[])
        self.assertIsNone(result["duration_s"])
        self.assertEqual(result["description"],"Athlete's course text")

    def test_invalid_range_does_not_contact_network(self):
        client=ICUClient("synthetic-secret")
        client._opener=MagicMock()
        for oldest,newest in ((END,DAY),("2040-5-1",END),("2030-01-01",END)):
            with self.subTest(oldest=oldest),self.assertRaises(ValueError):
                client.planned_workouts(oldest,newest)
        client._opener.open.assert_not_called()

    def test_missing_identity_or_invalid_structure_is_not_normalized_as_empty(self):
        for changes in ({"id":None},{"start_date_local":"invalid"},{"workout_doc":{"steps":{}}},
                        {"workout_doc":{"steps":[{"duration":"five"}]}},
                        {"workout_doc":{"steps":[{"duration":float("nan")}]}}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                icu_calendar.normalize(event(**changes))


class CalendarIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{"INTERVALS_API_KEY":"synthetic-calendar-key",
                                       "INTERVALS_ATHLETE_ID":"0"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.svc=Service(":memory:")
        self.addCleanup(self.svc.store.close)

    def fetch(self, rows, oldest=DAY,newest=END):
        with patch.object(ICUClient,"planned_workouts",return_value=rows) as fetch:
            out=self.svc.call("get_icu_workouts",{"oldest":oldest,"newest":newest})
            fetch.assert_called_once_with(oldest,newest)
            return out

    def cached(self, **extra):
        return self.svc.call("get_icu_workouts",{"oldest":DAY,"newest":END,"refresh":False,**extra})

    def test_cache_and_full_summary_human_have_no_network_or_writes_to_activity(self):
        result=self.fetch([event()])
        self.assertEqual(result["status"],"success")
        self.assertEqual(result["known_planned_minutes"],60)
        with patch.object(ICUClient,"planned_workouts",side_effect=AssertionError("No network")):
            self.assertEqual(self.cached()["workouts"],result["workouts"])
            compact=self.cached(detail="summary")
            self.assertNotIn("workout_doc",compact["workouts"][0])
            self.assertEqual(compact["workouts"][0]["structured_step_count"],2)
            human=self.cached(detail="human")["text"]
            self.assertIn("3 组",human)
            self.assertIn("180 W",human)
            self.assertIn("%ftp",human)
        self.assertEqual(self.svc.store.records("activity"),[])
        self.assertEqual(self.svc.store.records("wellness"),[])
        self.assertEqual(self.svc.call("get_goal",{}),{"goal":None})

    def test_unqueried_empty_and_incomplete_window_are_distinct(self):
        self.assertEqual(self.cached()["status"],"not_synced")
        self.assertFalse(self.cached()["empty_window_confirmed"])
        self.fetch([],newest="2040-05-03")
        self.assertEqual(self.cached()["status"],"window_not_covered")
        self.assertFalse(self.cached()["empty_window_confirmed"])
        result=self.fetch([])
        self.assertTrue(result["empty_window_confirmed"])

    def test_new_snapshot_reflects_remote_moves_deletions_without_creating_duplicates(self):
        self.fetch([event(),event(102,day="2040-05-03")])
        self.fetch([event(101,day="2040-05-04")])
        result=self.cached()
        self.assertEqual([w["event_id"] for w in result["workouts"]],[101])
        self.assertEqual(result["workouts"][0]["date"],"2040-05-04")
        self.fetch([])
        self.assertEqual(self.cached()["workouts"],[])
        self.assertEqual(len(self.svc.store.records("icu_calendar")),1)

    def test_failed_fetch_preserves_cache_and_does_not_claim_empty_or_current(self):
        previous=self.fetch([event()])
        with patch.object(ICUClient,"planned_workouts",side_effect=ICUError(status=403,reason="forbidden")):
            result=self.svc.call("get_icu_workouts",{"oldest":DAY,"newest":END})
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["workouts"],previous["workouts"])
        self.assertEqual(result["fetched_at"],previous["fetched_at"])
        self.assertFalse(result["empty_window_confirmed"])
        self.assertEqual(result["last_attempt"]["error"]["http_status"],403)

    def test_malformed_snapshot_does_not_erase_previously_read_courses(self):
        before=self.fetch([event()])
        result=self.fetch([event(),{"id":999}])
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["workouts"],before["workouts"])

    def test_cache_is_isolated_by_credential_and_account(self):
        self.fetch([event()])
        for override in ({"INTERVALS_API_KEY":"another-synthetic-key"},{"INTERVALS_ATHLETE_ID":"i1234"}):
            with self.subTest(override=override),patch.dict(os.environ,override):
                self.assertEqual(self.cached()["status"],"not_synced")
                self.assertEqual(self.cached()["workouts"],[])
        self.assertEqual(self.cached()["workout_count"],1)
        payload=json.dumps(self.svc.store.records("icu_calendar"))
        self.assertNotIn("synthetic-calendar-key",payload)

    def test_prepare_analysis_refreshes_calendar_automatically_and_offline_never_does(self):
        client=MagicMock()
        client.planned_workouts.return_value=[event()]
        client.activities.return_value=[]
        client.wellness.return_value=[]
        client.load_model.return_value=[]
        client.athlete_profile.return_value={}
        with patch.object(ICUClient,"from_env",return_value=client):
            result=self.svc.call("prepare_analysis",{"as_of":DAY,"ftp":200,"history_days":7})
        client.planned_workouts.assert_called_once_with("2040-04-25",END)
        self.assertEqual(result["icu_calendar"]["workout_count"],1)
        with patch.object(ICUClient,"from_env",side_effect=AssertionError("No network")):
            offline=self.svc.call("prepare_analysis",{"as_of":DAY,"ftp":200,"refresh":False})
        self.assertEqual(offline["icu_calendar"]["workout_count"],1)

    def test_existing_courses_prevent_duplicate_plan_and_are_not_actual_training(self):
        self.fetch([event()])
        args={"as_of":DAY,"ftp":200}
        analysis=self.svc.call("analyze",args)
        self.assertEqual(analysis["activities"],[])
        self.assertEqual(analysis["load"]["known_minutes"],0)
        result=self.svc.call("propose_plan",args)
        self.assertEqual(result["status"],"existing_icu_workouts")
        self.assertIsNone(result["plan"])
        self.assertFalse(result["saved"])
        self.assertEqual(self.svc.store.proposals(),[])
        self.assertIsNone(self.svc.store.active_coach())
        self.assertEqual(result["icu_calendar"]["workout_count"],1)
        for name in ("propose_plan","update_coaching","coach_review","analyze"):
            with self.subTest(name=name):
                compact=self.svc.call(name,{**args,"detail":"summary"})
                self.assertEqual(compact["icu_calendar"]["workout_count"],1)
                self.assertNotIn("workout_doc",compact["icu_calendar"]["workouts"][0])
                human=self.svc.call(name,{**args,"detail":"human"})["text"]
                self.assertIn("Synthetic intervals",human)

    def test_existing_local_block_is_unchanged_even_when_apply_requested(self):
        p=coaching_plan(DAY)
        proposal=self.svc.store.proposal(p)
        coaching.start(self.svc.store,proposal,DAY)
        before=deepcopy(self.svc.store.active_coach())
        self.fetch([event(paired_activity_id="i_synthetic")])
        result=self.svc.call("update_coaching",{"as_of":DAY,"ftp":200,"apply":True})
        self.assertEqual(result["status"],"existing_icu_workouts")
        self.assertFalse(result["applied"])
        self.assertEqual(self.svc.store.active_coach(),before)
        review=self.svc.call("coach_review",{"as_of":DAY,"ftp":200})
        self.assertEqual(review["icu_calendar"]["workout_count"],1)
        self.assertEqual(review["current_week"]["confirmed_sessions"],0)

    def test_calendar_records_are_not_misidentified_as_restricted_activity(self):
        result=self.fetch([event()])
        proposal={"id":"synthetic","status":"proposed","plan":{"icu_calendar":result}}
        self.assertNotIn("payload_withheld",safe_proposal(proposal))
