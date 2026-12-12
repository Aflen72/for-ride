"""Integration regressions with in-memory records and mocked remote streams."""
import unittest
from unittest.mock import patch
from datetime import date, timedelta

from indoor_coach.service import Service
from indoor_coach.icu import ICUClient, ICUError
from indoor_coach.analysis import analyze


class NativeStreamsTests(unittest.TestCase):
    def test_native_irregular_axis_is_preserved_without_false_step_seconds(self):
        raw=[{"type":"time","data":[0,1,3,6]},{"type":"watts","data":[100,110,120,130]},
             {"type":"heartrate","data":[100,101,102,103]}]
        client=ICUClient("synthetic-key")
        with patch.object(client,"_request_json",return_value=raw):
            got=client.streams("i123")
        self.assertEqual(got["streams"]["time"],[0,1,3,6])
        self.assertEqual(got["sampling"],"native")
        self.assertIsNone(got["step_s"])
        self.assertEqual(got["points"],4)

    def test_misalignment_and_invalid_time_fail_explicitly(self):
        client=ICUClient("synthetic-key")
        for times,watts in (([0,1,2],[1]),([0,0,1],[1,2,3]),([0,None,2],[1,2,3])):
            with patch.object(client,"_request_json",return_value=[
                    {"type":"time","data":times},{"type":"watts","data":watts}]):
                with self.assertRaises(ICUError):
                    client.streams("i123")


class ServiceWiringTests(unittest.TestCase):
    def setUp(self):
        self.s=Service(":memory:")
        self.addCleanup(self.s.store.close)

    def seed(self):
        rides,wellness,days=[],[],[]
        start=date(2040,6,1)
        for i in range(28):
            day=(start+timedelta(days=i)).isoformat()
            days.append({"date":day,"status":"complete" if i%2==0 else "rest"})
            if i%2==0:
                rides.append({"id":f"synthetic-{i}","date":day,"source":"UPLOAD","sport":"Ride","indoor":True,
                              "duration_s":3600,"avg_power_w":140,"normalized_power_w":140,"avg_hr_bpm":130,
                              "hr_zone_upper_bpm":[120,150,200],"hr_zone_time_s":[200,3000,400]})
            wellness.append({"date":day,"sleep_hours":7+i/100,"hrv_ms":60+i/10,"resting_hr_bpm":48+i/20,
                             "device":"synthetic-band","hrv_type":"XIAOMI_OVERNIGHT"})
        self.s.call("import_activities",{"records":rides})
        self.s.call("import_wellness",{"records":wellness})
        self.s.call("import_training_days",{"records":days})

    def test_full_trends_plan_summary_human_and_fixed_watt_export(self):
        self.seed()
        self.s.call("set_goal",{"goal":{"type":"endurance","weekly_hours":4,
                    "weekly_sessions":3,"availability":{"1":40,"3":60,"6":120},"max_session_minutes":90}})
        trends=self.s.call("analyze_trends",{"as_of":"2040-06-28","ftp":200})
        self.assertEqual(trends["history"]["complete_weeks"],4)
        self.assertEqual(trends["correlations"]["骑行负荷→次日 HRV"]["status"],"ok")
        saved=self.s.call("propose_plan",{"as_of":"2040-06-28","ftp":200})
        plan=saved["plan"]
        self.assertLessEqual(plan["sessions"],3)
        self.assertTrue(plan["rationale"]["training_history"]["complete_weeks"]==4)
        summary=self.s.call("get_proposal",{"proposal_id":saved["id"],"detail":"summary"})
        self.assertEqual(summary["plan"]["planning_limits"],plan["planning_limits"])
        human=self.s.call("get_proposal",{"proposal_id":saved["id"],"detail":"human"})
        self.assertIn(f"比周时间预算少安排 {plan['unmet_target_minutes']} 分钟",human["text"])
        preview=self.s.call("preview_icu",{"proposal_id":saved["id"],"account":"123",
                             "timezone":"Asia/Shanghai","selection":"week"})
        self.assertIsInstance(preview,dict)

    def test_training_day_validation_is_atomic(self):
        with self.assertRaises(ValueError):
            self.s.call("import_training_days",{"records":[{"date":"2040-06-01","status":"rest"},
                       {"date":"2040-06-02","status":"guessed"}]})
        self.assertEqual(self.s.store.records("training_day"),[])

    def test_sync_skips_restricted_unmeasured_and_quarantined_caches(self):
        self.seed()
        rows=self.s.store.records("activity")
        self.s.call("import_activities",{"records":[{**rows[0],"source":"STRAVA"},{**rows[1],"value_provenance":"estimated"}]})
        self.s.store.save_icu_sync("2040-06-01","2040-06-28",[],[],"partial",
                                   {"skipped_activity_ids":[rows[2]["id"]]})
        candidates=[]
        def fake(ident):
            candidates.append(ident)
            return {"id":ident,"points":2,"sampling":"native","step_s":1,
                    "streams":{"time":[0,1],"watts":[140,140],"heartrate":[130,130]}}
        with patch("indoor_coach.service.ICUClient.from_env",return_value=ICUClient("fake")):
            with patch.object(ICUClient,"streams",side_effect=fake):
                self.s.call("sync_streams",{"oldest":"2040-06-01","newest":"2040-06-28","max_activities":50})
        self.assertNotIn(rows[0]["id"],candidates)
        self.assertNotIn(rows[1]["id"],candidates)
        self.assertNotIn(rows[2]["id"],candidates)


class ReferenceSourceTests(unittest.TestCase):
    def test_same_device_name_but_changed_source_is_not_same_reference(self):
        health=[{"date":f"2040-06-{i:02}","sleep_hours":8,"hrv_ms":60,"device":"same","hrv_type":"RMSSD"} for i in range(1,6)]
        provenance=[]
        for row in health:
            source="manual" if row["date"]=="2040-06-05" else "icu"
            provenance.append({"date":row["date"],"sources":{source:row},
                               "selected_sources":{k:source for k in row}})
        result=analyze([],health,as_of="2040-06-05",provenance=provenance)
        self.assertEqual(result["dimensions"]["hrv_ms"]["reference"]["sample_count"],0)
        self.assertEqual(result["dimensions"]["sleep_hours"]["reference"]["sample_count"],0)
