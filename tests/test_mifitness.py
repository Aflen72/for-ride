"""Synthetic connector schema and ingestion regressions. No real login or network."""
from copy import deepcopy
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import os
import sys
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from indoor_coach import mifitness
from indoor_coach.mifitness_worker import read_sleep, prepare_connector
from indoor_coach.service import Service

DAY = "2040-11-14"
END = date.fromisoformat(DAY)


def make_database(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE sleep_sessions(user_id TEXT, start_at TEXT, end_at TEXT,
            time_asleep_minutes REAL, is_nap INT, stages TEXT);
        CREATE TABLE heart_rate_samples(user_id TEXT, timestamp TEXT, bpm REAL, sample_type TEXT);
        CREATE TABLE daily_activity(user_id TEXT, date TEXT, steps INTEGER, distance_m REAL,
            active_kcal REAL, active_minutes REAL);
        CREATE TABLE spo2_samples(user_id TEXT, timestamp TEXT, spo2_pct REAL);
        CREATE TABLE stress_samples(user_id TEXT, timestamp TEXT, stress_score REAL);
        CREATE TABLE workouts(user_id TEXT, start_at TEXT, duration_minutes REAL);
    """)
    # UTC wake date is Nov 13, but local wake date is Nov 14.
    db.execute("INSERT INTO sleep_sessions VALUES(?,?,?,?,?,?)",
               ("synthetic-user", "2040-11-13T09:30:00+00:00", "2040-11-13T16:30:00+00:00",
                420, 0, json.dumps([{"stage":"deep","minutes":0},
                                   {"stage":"light","minutes":400},{"stage":"rem","minutes":20}])))
    db.execute("INSERT INTO sleep_sessions VALUES(?,?,?,?,?,?)",
               ("synthetic-user","2040-11-14T01:00:00+00:00","2040-11-14T09:00:00+00:00",480,1,None))
    db.executemany("INSERT INTO heart_rate_samples VALUES(?,?,?,?)", [
        ("synthetic-user","2040-11-13T17:00:00+00:00",55,"resting"),
        ("synthetic-user","2040-11-13T22:00:00+00:00",48,"resting"),
        ("synthetic-user","2040-11-14T03:00:00+00:00",140,"automatic")])
    db.execute("INSERT INTO daily_activity VALUES(?,?,?,?,?,?)",("synthetic-user",DAY,0,0,0,0))
    db.execute("INSERT INTO workouts VALUES(?,?,?)",("synthetic-user","2040-11-13T23:00:00+00:00",30))
    db.commit()
    db.close()


class LocalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "synthetic.db"
        make_database(self.path)

    def test_wake_date_timezone_naps_and_latest_resting_sample(self):
        data = mifitness.read_local(self.path,1,END)
        self.assertEqual(data["rejected_rows"],0)
        self.assertEqual(data["records"],[{"date":DAY,"sleep_hours":7.0,"bedtime":"17:30",
                                         "deep_sleep_pct":0.0,"light_sleep_pct":95.2,"resting_hr_bpm":48}])
        extras = data["extras"][0]
        self.assertEqual(extras["steps"],0)
        self.assertEqual(extras["mi_workouts"],1)
        self.assertEqual(extras["mi_workout_minutes"],30)
        self.assertEqual(extras["hr_samples"],3)
        self.assertEqual(extras["hr_max"],140)
        self.assertEqual(data["sleep_sessions"][DAY]["end"],"2040-11-14T00:30:00+08:00")

    def test_read_only_and_missing_database_not_created(self):
        db = mifitness._open_local(self.path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM sleep_sessions")
        finally:
            db.close()
        missing = self.path.with_name("missing.db")
        with self.assertRaisesRegex(mifitness.SourceError,"database_not_found"):
            mifitness.read_local(missing,1,END)
        self.assertFalse(missing.exists())

    def test_schema_failure_is_not_empty_data(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE heart_rate_samples")
        with self.assertRaisesRegex(mifitness.SourceError,"incompatible_or_unreadable_database"):
            mifitness.read_local(self.path,1,END)

    def test_multiple_accounts_are_not_combined(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO workouts VALUES(?,?,?)",("second-user",DAY+"T06:00:00+08:00",20))
        with self.assertRaisesRegex(mifitness.SourceError,"multiple_accounts"):
            mifitness.read_local(self.path,1,END)

    def test_naive_time_and_invalid_values_are_counted(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO heart_rate_samples VALUES(?,?,?,?)",
                       ("synthetic-user",DAY+"T07:00:00",60,"resting"))
            db.execute("INSERT INTO spo2_samples VALUES(?,?,?)",
                       ("synthetic-user",DAY+"T09:00:00+08:00",0))
        data = mifitness.read_local(self.path,1,END)
        self.assertEqual(data["rejected_rows"],2)
        self.assertEqual(data["records"][0]["resting_hr_bpm"],48)
        self.assertNotIn("spo2_min",data["extras"][0])

    def test_partial_sleep_stages_do_not_invent_percentages(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE sleep_sessions SET stages=?", (json.dumps([{"stage":"deep","minutes":30}]),))
        row=mifitness.read_local(self.path,1,END)["records"][0]
        self.assertNotIn("deep_sleep_pct",row)

    def test_missing_rem_is_not_assumed_zero(self):
        stages=[{"stage":"deep","minutes":100},{"stage":"light","minutes":320}]
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE sleep_sessions SET stages=?", (json.dumps(stages),))
        row=mifitness.read_local(self.path,1,END)["records"][0]
        self.assertNotIn("deep_sleep_pct",row)

    def test_missing_required_column_has_structured_failure(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE heart_rate_samples DROP COLUMN sample_type")
        with self.assertRaisesRegex(mifitness.SourceError,"incompatible_or_unreadable_database"):
            mifitness.read_local(self.path,1,END)

    def test_cloud_failure_and_disabled_are_explicit(self):
        with patch.object(mifitness,"local_db_path",return_value=self.path), \
             patch.object(mifitness,"fetch_cloud",side_effect=mifitness.SourceError("cloud_timeout")) as cloud:
            result=mifitness.collect(1,END)
            self.assertEqual(result["status"],"partial")
            self.assertEqual(result["sources"]["cloud"],{"status":"failed","reason":"cloud_timeout"})
            self.assertTrue(result["records"]["mifitness_local"])
            result=mifitness.collect(1,END,cloud=False)
            self.assertEqual(result["status"],"success")
            self.assertEqual(result["sources"]["cloud"]["status"],"disabled")
            self.assertEqual(cloud.call_count,1)

    def test_account_mismatch_withholds_all_sources(self):
        cloud={"records":[{"date":DAY,"sleep_hours":8}],"scope":"different-account"}
        with patch.object(mifitness,"local_db_path",return_value=self.path), \
             patch.object(mifitness,"fetch_cloud",return_value=cloud):
            result=mifitness.collect(1,END)
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["records"],{})
        self.assertEqual(result["extras"],[])


class WorkerProcessTests(unittest.TestCase):
    def test_missing_connector_returns_structured_failure_from_real_child(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(mifitness.SourceError,"connector_not_found"):
                mifitness.fetch_cloud(Path(root),1,END)


class FakeCloudAdapter:
    user_id="synthetic-user"
    def __init__(self,items): self.items=items
    async def _fetch_key(self,key,start,end): return self.items
    def _parse_value(self,item): return item["value"]
    def _timestamp_to_datetime(self,value,offset):
        return datetime.fromtimestamp(value,timezone(timedelta(seconds=offset)))


def cloud_item(day=13,hrv=60,nap=False):
    start=datetime(2040,11,day,9,30,tzinfo=timezone.utc)
    end=start+timedelta(hours=7)
    return {"zone_offset":0,"time":int(end.timestamp()),
            "value":{"bedtime":int(start.timestamp()),"wake_up_time":int(end.timestamp()),
                     "duration":420,"awake_duration":0,"is_nap":nap,"avg_hrv":hrv,
                     "sleep_deep_duration":0,"sleep_light_duration":400,"sleep_rem_duration":20}}


class CloudTests(unittest.IsolatedAsyncioTestCase):
    async def test_sleep_payload_is_bound_to_session_and_zero_stage_is_preserved(self):
        adapter=FakeCloudAdapter([cloud_item(hrv=99,nap=True),cloud_item()])
        data=await read_sleep(adapter,1,END,"Asia/Shanghai")
        row=data["records"][0]
        self.assertEqual(row["date"],DAY)
        self.assertEqual(row["hrv_ms"],60)
        self.assertEqual(row["hrv_type"],"XIAOMI_OVERNIGHT")
        self.assertEqual(row["deep_sleep_pct"],0)

    async def test_missing_hrv_does_not_borrow_another_sessions_payload(self):
        adapter=FakeCloudAdapter([cloud_item(day=13),cloud_item(day=14,hrv=None)])
        data=await read_sleep(adapter,2,END+timedelta(days=1),"Asia/Shanghai")
        rows={row["date"]:row for row in data["records"]}
        self.assertEqual(rows[DAY]["hrv_ms"],60)
        self.assertNotIn("hrv_ms",rows["2040-11-15"])

    async def test_invalid_hrv_preserves_sleep_and_counts_field_separately(self):
        data=await read_sleep(FakeCloudAdapter([cloud_item(hrv=0)]),1,END,"Asia/Shanghai")
        self.assertEqual(data["records"][0]["sleep_hours"],7)
        self.assertNotIn("hrv_ms",data["records"][0])
        self.assertEqual(data["rejected_rows"],0)
        self.assertEqual(data["invalid_field_counts"]["hrv_ms"],1)


class ConnectorConfigTests(unittest.TestCase):
    def test_relative_database_and_log_paths_are_bound_to_repo(self):
        with tempfile.TemporaryDirectory() as root:
            repo=Path(root)
            (repo/"src/mi_fitness_mcp").mkdir(parents=True)
            config=mifitness.config_path(repo)
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"database_path":"data/test.db","logs_path":"logs/test.log"}))
            fake=SimpleNamespace(Config=lambda **values:SimpleNamespace(**values))
            with patch.dict(sys.modules,{"mi_fitness_mcp.config":fake}), \
                 patch.object(sys,"path",list(sys.path)), patch.dict(os.environ,{"MIFITNESS_DB":""}):
                parsed=prepare_connector(repo)
            # Windows can spell the same temp directory using its 8.3 alias.
            expected_root = repo.resolve()
            self.assertEqual(parsed.database_path,expected_root/"data/test.db")
            self.assertEqual(parsed.logs_path,expected_root/"logs/test.log")
            self.assertFalse(parsed.database_path.exists())


def batch(local=None,cloud=None,status="success"):
    return {"records":{"mifitness_local":local or [],"mifitness_cloud":cloud or []},
            "extras":[],"status":status,"sources":{"local":{"status":"success"},
            "cloud":{"status":"success" if status=="success" else "failed","reason":"cloud_timeout"}},
            "oldest":DAY,"newest":DAY,"device":mifitness.DEFAULT_DEVICE,"timezone":"Asia/Shanghai"}


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.service=Service(":memory:")
        self.addCleanup(self.service.store.close)

    def sync(self,data):
        with patch.object(mifitness,"collect",return_value=deepcopy(data)):
            return self.service.call("sync_mifitness",{"days":1,"as_of":DAY})

    def test_source_priority_manual_preservation_and_idempotence(self):
        self.service.call("import_wellness",{"records":[{"date":DAY,"sleep_hours":8}]})
        data=batch([{"date":DAY,"sleep_hours":7,"resting_hr_bpm":48}],
                   [{"date":DAY,"sleep_hours":6,"hrv_ms":60,"hrv_type":"XIAOMI_OVERNIGHT","device":"Synthetic Band"}])
        imported=self.sync(data)
        self.sync(data)
        self.assertEqual(imported["stored"],1)
        self.assertEqual(imported["source_records_stored"],2)
        self.assertEqual(imported["manual_overrides"][0]["date"],DAY)
        self.assertIn("sleep_hours",imported["manual_overrides"][0]["fields"])
        self.assertFalse(imported["manual_overrides"][0]["device_label_matches"])
        rows=self.service.store.records("wellness")
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]["sleep_hours"],rows[0]["hrv_ms"],rows[0]["resting_hr_bpm"]),(8,60,48))
        provenance=self.service.store.wellness_provenance()[0]
        self.assertEqual(provenance["sources"]["manual"],{"date":DAY,"sleep_hours":8})
        self.assertEqual(provenance["selected_sources"]["hrv_ms"],"mifitness_cloud")
        self.assertIn("sleep_hours",provenance["conflict_fields"])

    def test_cloud_outage_preserves_cloud_snapshot_and_reports_status(self):
        self.sync(batch(cloud=[{"date":DAY,"sleep_hours":7,"hrv_ms":60,"hrv_type":"XIAOMI_OVERNIGHT"}]))
        imported=self.sync(batch(local=[{"date":DAY,"resting_hr_bpm":49}],status="partial"))
        self.assertEqual(imported["cached_source_days"]["cloud"],1)
        self.assertEqual(self.service.store.records("wellness")[0]["hrv_ms"],60)
        latest=self.service.store.records("source_sync")[0]
        self.assertEqual(latest["status"],"partial")
        with patch.object(mifitness,"freshness",return_value={"age_days":0,"newest_sleep_day":DAY}):
            health=self.service.call("data_health",{})
        self.assertEqual(health["latest_mifitness_attempt"]["sources"]["cloud"]["status"],"failed")
        self.assertFalse(health["ok"])

    def test_automatic_sleep_stages_do_not_mix_sessions(self):
        self.sync(batch(local=[{"date":DAY,"sleep_hours":7,"deep_sleep_pct":20}],
                        cloud=[{"date":DAY,"sleep_hours":8}]))
        row=self.service.store.records("wellness")[0]
        self.assertEqual(row["sleep_hours"],8)
        self.assertIsNone(row["deep_sleep_pct"])

    def test_failed_batch_rolls_back_wellness_and_diagnostic(self):
        data=batch(local=[{"date":DAY,"sleep_hours":7}])
        data["extras"]=[{"date":""}]
        with self.assertRaises(ValueError):
            self.sync(data)
        self.assertEqual(self.service.store.records("wellness"),[])
        self.assertEqual(self.service.store.records("source_sync"),[])

    def test_invalid_arguments_do_not_start_connector(self):
        with patch.object(mifitness,"collect") as collect:
            for args in ({"days":True},{"cloud":"yes"},{"as_of":"bad-date"},{"device":""}):
                with self.assertRaises(ValueError):
                    self.service.call("sync_mifitness",args)
            collect.assert_not_called()
