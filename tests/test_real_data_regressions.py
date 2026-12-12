"""Synthetic regressions from field validation; no personal records or goals."""
from datetime import date, timedelta
import unittest
from unittest.mock import patch

from indoor_coach import metrics, mifitness
from indoor_coach.analysis import recommend
from indoor_coach.service import Service


class CalendarWindowTests(unittest.TestCase):
    def test_four_week_window_preserves_both_boundary_weeks_without_future_missing(self):
        end=date.fromisocalendar(2040,10,4)
        start=end-timedelta(days=27)
        loads={(start+timedelta(days=i)).isoformat():float(i+1) for i in range(28)}
        block=metrics.monotony_strain(loads,weeks=4,window_start=start.isoformat(),window_end=end.isoformat())
        self.assertEqual(len(block["weeks"]),5)
        self.assertEqual(sum(w["days"] for w in block["weeks"]),28)
        self.assertEqual([block["weeks"][i]["status"] for i in (0,-1)],["partial_window","partial_window"])
        self.assertEqual(sum(w["status"]=="ok" for w in block["weeks"]),3)
        self.assertTrue(all(not w["missing_days"] for w in block["weeks"]))
        self.assertTrue(all(not start.isoformat()<=d<=end.isoformat()
                            for w in block["weeks"] for d in w["outside_window_days"]))

    def test_real_missing_inside_partial_week_is_still_reported(self):
        end=date.fromisocalendar(2040,10,4)
        start=end-timedelta(days=3)
        loads={(start+timedelta(days=i)).isoformat():None if i==1 else 40 for i in range(4)}
        block=metrics.monotony_strain(loads,window_start=start.isoformat(),window_end=end.isoformat())
        row=block["weeks"][0]
        self.assertEqual(row["status"],"partial_window")
        self.assertEqual(row["missing_days"],[(start+timedelta(days=1)).isoformat()])
        self.assertEqual(len(row["outside_window_days"]),3)


class MissingCurrentFieldTests(unittest.TestCase):
    def setUp(self):
        self.s=Service(":memory:")
        self.addCleanup(self.s.store.close)
        self.today=date.fromisocalendar(2040,10,4)
        rows=[{"date":(self.today-timedelta(days=i)).isoformat(),"sleep_hours":7.5,
               "hrv_ms":65,"hrv_type":"DECLARED_OVERNIGHT","device":"synthetic-wearable",
               "resting_hr_bpm":48} for i in range(1,8)]
        rows.append({"date":self.today.isoformat(),"resting_hr_bpm":51,"device":"synthetic-wearable"})
        # A future row must never become the last observed value for today's report.
        rows.append({"date":(self.today+timedelta(days=1)).isoformat(),"sleep_hours":9,
                     "device":"synthetic-wearable"})
        self.s.call("import_wellness",{"records":rows})

    def test_missing_today_does_not_erase_history_or_copy_yesterdays_value(self):
        result=self.s.call("analyze",{"as_of":self.today.isoformat()})
        dim=result["dimensions"]["sleep_hours"]
        self.assertIsNone(dim["current"])
        self.assertIsNone(dim["delta"])
        self.assertEqual(dim["reference"]["sample_count"],0)
        self.assertEqual(dim["reference"]["history_sample_count"],7)
        self.assertEqual(dim["reference"]["comparison_status"],"current_missing")
        self.assertEqual(dim["latest_observation"]["date"],(self.today-timedelta(days=1)).isoformat())
        self.assertEqual(dim["latest_observation"]["age_days"],1)
        issue=next(r for r in result["data_review"]["issues"] if r["code"]=="sleep_hours_reference_unavailable")
        self.assertEqual(issue["evidence"]["history_count"],7)

    def test_summary_and_human_preserve_historical_coverage(self):
        args={"as_of":self.today.isoformat()}
        full=self.s.call("analyze",args)
        summary=self.s.call("analyze",{**args,"detail":"summary"})
        human=self.s.call("analyze",{**args,"detail":"human"})["text"]
        self.assertEqual(summary["dimensions"]["sleep_hours"]["latest_observation"],
                         full["dimensions"]["sleep_hours"]["latest_observation"])
        self.assertEqual(summary["dimensions"]["sleep_hours"]["reference"]["history_sample_count"],7)
        self.assertIn("历史 7 天",human)
        self.assertIn("当前缺测",human)
        self.assertIn("滞后 1 天",human)


class LocalDeviceIdentityTests(unittest.TestCase):
    def test_no_hrv_local_records_keep_configured_device_for_comparisons(self):
        today=date.fromisocalendar(2040,10,4)
        rows=[{"date":(today-timedelta(days=i)).isoformat(),"sleep_hours":7+i/20,"resting_hr_bpm":46+i}
              for i in range(12)]
        payload={"records":rows,"extras":[],"scope":"synthetic-scope"}
        with patch.object(mifitness,"read_local",return_value=payload), patch.object(mifitness,"fetch_cloud") as cloud:
            result=mifitness.collect(days=12,end=today,cloud=False,device="synthetic-wearable")
        cloud.assert_not_called()
        self.assertTrue(all(r["device"]=="synthetic-wearable" for r in result["records"]["mifitness_local"]))
        self.assertTrue(all("hrv_ms" not in r for r in result["records"]["mifitness_local"]))
        svc=Service(":memory:")
        self.addCleanup(svc.store.close)
        svc.store.save_wellness(result["records"]["mifitness_local"],"mifitness_local")
        analyzed=svc.call("analyze",{"as_of":today.isoformat()})
        self.assertEqual(analyzed["dimensions"]["resting_hr_bpm"]["reference"]["sample_count"],7)
        trends=svc.call("analyze_trends",{"as_of":today.isoformat()})
        group=trends["correlations"]["前夜睡眠↔醒来日静息心率"]["groups"][0]
        self.assertEqual(group["pairs"],12)
        self.assertEqual(group["x_series"][1],"synthetic-wearable")


class ProvisionalDraftTests(unittest.TestCase):
    def test_unconfirmed_schedule_and_evidence_cap_are_not_capacity_claims(self):
        analysis={"as_of":"2040-03-08","ftp_w":210,"dimensions":{},"caution_flags":[],
                  "load":{"known_minutes":0,"tss_complete":False},"activities":[],
                  "training_history":{"latest_known_minutes":0,"weeks":[],"observed_sessions":[]}}
        draft=recommend(analysis,goal={"type":"event","weekly_hours":4,"weekly_sessions":3})
        self.assertEqual(draft["weekly_target_minutes"],240)
        self.assertEqual(draft["planned_minutes"],90)
        self.assertIn("starter_volume_limit",draft["constraint_reasons"])
        self.assertNotIn("recent_volume_ceiling",draft["constraint_reasons"])
        self.assertFalse(draft["planning_limits"]["cap_is_capacity_assessment"])
        self.assertFalse(draft["planning_limits"]["availability_confirmed"])
        self.assertEqual(draft["planning_limits"]["availability_basis"],"assumed_all_weekdays")
        svc=Service(":memory:")
        self.addCleanup(svc.store.close)
        saved=svc.store.proposal(draft)
        human=svc.call("get_proposal",{"proposal_id":saved["id"],"detail":"human"})["text"]
        self.assertIn("先用短课建立连续训练记录",human)
        self.assertNotIn("不是对你的实际能力",human)
        self.assertIn("日期按默认可用时间试排",human)
        self.assertEqual(svc.call("get_goal",{})["goal"],None)

    def test_saved_availability_is_not_labelled_assumed(self):
        analysis={"as_of":"2040-03-08","dimensions":{},"load":{}}
        draft=recommend(analysis,goal={"availability":{"1":30},"weekly_sessions":1})
        self.assertTrue(draft["planning_limits"]["availability_confirmed"])
        self.assertEqual(draft["planning_limits"]["availability_basis"],"saved_preferences")
        self.assertNotIn("availability_not_configured",draft["constraint_reasons"])
