"""Synthetic integration fixtures for source, time and coverage isolation."""
from datetime import date, timedelta
import unittest

from indoor_coach import insights
from indoor_coach.training import daily_history, recent_history
def steady():
    times = list(range(0,3601,10))
    return {"time":times,"watts":[140]*len(times),
            "heartrate":[120 if t<1800 else 130 for t in times]}


def fixtures(n=14):
    activities, health, provenance, days = [], [], [], []
    for i in range(n):
        day = (date(2040,6,1)+timedelta(days=i)).isoformat()
        activities.append({"id":f"a-{day}","date":day,"source":"UPLOAD","sport":"Ride","indoor":True,
                           "duration_s":3600,"normalized_power_w":140+i,"avg_hr_bpm":130,
                           "hr_zone_upper_bpm":[120,150,200],"hr_zone_time_s":[60,3000,540]})
        row = {"date":day,"sleep_hours":7+i/20,"resting_hr_bpm":45+i/3,"hrv_ms":60+i,"device":"band-a","hrv_type":"XIAOMI_OVERNIGHT"}
        health.append(row)
        provenance.append({"date":day,"sources":{"mifitness_cloud":dict(row)},
                           "selected_sources":{k:"mifitness_cloud" for k in row if k!="date"}})
        days.append({"date":day,"status":"complete"})
    return activities, health, provenance, days


class InsightTests(unittest.TestCase):
    def setUp(self):
        self.a,self.w,self.p,self.days=fixtures()

    def build(self, **kw):
        return insights.build(self.a,self.w,kw.pop("streams",{}),kw.pop("as_of","2040-06-14"),200,
                              provenance=self.p,training_days=self.days,**kw)

    def test_exact_window_and_lag_ends_at_as_of(self):
        result=self.build(weeks=2)
        self.assertEqual(result["window"]["start"],"2040-06-01")
        block=result["correlations"]["骑行负荷→次日 HRV"]["groups"][0]
        self.assertEqual(block["pairs"],13)
        self.assertEqual(block["paired_dates"][-1]["y"],"2040-06-14")
        self.assertNotIn("睡眠→当日输出",result["correlations"])

    def test_source_device_and_hrv_type_changes_split_series(self):
        for field,value in (("device","band-b"),("hrv_type","RMSSD")):
            with self.subTest(field=field):
                self.a,self.w,self.p,self.days=fixtures()
                for meta in self.p[7:]:
                    meta["sources"]["mifitness_cloud"][field]=value
                block=self.build()["correlations"]["前夜睡眠↔醒来日 HRV"]
                self.assertEqual([b["pairs"] for b in block["groups"]],[7,7])
                self.assertEqual(block["status"],"insufficient_comparable_pairs")
        for meta in self.p[7:]:
            meta["sources"]["manual"]=meta["sources"].pop("mifitness_cloud")
            meta["selected_sources"]={k:"manual" for k in meta["selected_sources"]}
        self.assertEqual(len(self.build()["correlations"]["前夜睡眠↔醒来日 HRV"]["groups"]),2)

    def test_each_field_uses_own_snapshot_device(self):
        for meta in self.p:
            meta["sources"]["mifitness_local"]={**meta["sources"]["mifitness_cloud"],"device":"band-rhr"}
            meta["selected_sources"]["resting_hr_bpm"]="mifitness_local"
        groups=self.build()["correlations"]["骑行负荷→次日静息心率"]["groups"]
        self.assertEqual({tuple(g["y_series"]) for g in groups},
                         {("mifitness_cloud","band-a","resting_hr_bpm"),
                          ("mifitness_local","band-rhr","resting_hr_bpm")})

    def test_missing_metadata_is_excluded_instead_of_pooled(self):
        self.p=[]
        result=self.build()
        self.assertEqual(result["correlations"]["骑行负荷→次日 HRV"]["groups"],[])
        self.assertEqual(len(result["noncomparable_health_days"]["hrv_ms"]),14)

    def test_unknown_and_partial_day_load_are_not_zero(self):
        self.days=[]
        result=self.build()
        self.assertTrue(all(r["tss"] is None for r in result["daily_load"]))
        self.days=[{"date":"2040-06-01","status":"rest"}]
        self.a=[a for a in self.a if a["date"]!="2040-06-01"]
        first=next(r for r in self.build()["daily_load"] if r["date"]=="2040-06-01")
        self.assertEqual((first["status"],first["tss"]),("rest",0))

    def test_missing_power_sibling_invalidates_day_load(self):
        self.a.append({**self.a[0],"id":"missing","normalized_power_w":None})
        row=next(r for r in self.build()["daily_load"] if r["date"]=="2040-06-01")
        self.assertIsNone(row["tss"])

    def test_restricted_quarantined_future_and_foreign_streams_are_excluded(self):
        self.a[0]["source"]="STRAVA"
        streams={a["id"]:{"id":a["id"],"date":a["date"],"sampling":"native","streams":steady()} for a in self.a}
        streams["orphan"]={"date":"2040-06-01","sampling":"native","streams":steady()}
        result=self.build(streams=streams,as_of="2040-06-12",quarantined={self.a[1]["id"]})
        self.assertEqual(result["activities_considered"],10)
        self.assertEqual(len(result["decoupling"]),10)
        self.assertEqual({r["reason"] for r in result["excluded_activities"]},{"source_unavailable","quarantined"})
        self.assertNotIn("orphan",result["streams_available"])

    def test_legacy_streams_request_resync(self):
        a=self.a[0]
        result=self.build(streams={a["id"]:{"date":a["date"],"streams":steady()}})
        self.assertEqual(result["decoupling"][0]["status"],"legacy_downsampled")

    def test_partial_inventory_withholds_complete_day(self):
        rows=daily_history(self.a,"2040-06-14",200,days=14,training_days=self.days,
                           sync_days={"2040-06-14":"partial"})
        self.assertEqual(rows[-1]["status"],"incomplete")
        self.assertIsNone(rows[-1]["tss"])
        self.assertFalse(recent_history(rows)["weeks"][0]["complete"])

    def test_rest_conflict_cannot_erase_activity(self):
        self.days[0]["status"]="rest"
        row=next(r for r in self.build()["daily_load"] if r["date"]=="2040-06-01")
        self.assertIn("rest_conflicts_with_activity",row["issues"])
        self.assertIsNone(row["tss"])

    def test_sync_success_does_not_confirm_empty_day_rest(self):
        rows=daily_history([],"2040-06-14",200,days=1,sync_days={"2040-06-14":"success"})
        self.assertEqual(rows[0]["status"],"unknown")
        self.assertIsNone(rows[0]["tss"])

    def test_explicit_unknown_withholds_day_even_with_successful_inventory(self):
        rows=daily_history(self.a,"2040-06-14",200,days=1,
                           training_days=[{"date":"2040-06-14","status":"unknown"}],
                           sync_days={"2040-06-14":"success"})
        self.assertIsNone(rows[0]["tss"])

    def test_missing_ftp_is_unavailable_load_not_missing_training(self):
        result=insights.build(self.a,self.w,{},"2040-06-14",None,weeks=2,
                              provenance=self.p,training_days=self.days)
        self.assertTrue(all(r["status"]=="complete" for r in result["daily_load"]))
        self.assertTrue(all(r["load_status"]=="ftp_missing" for r in result["daily_load"]))
        weeks=result["monotony_strain"]["weeks"]
        self.assertTrue(any(w["load_unavailable_days"] for w in weeks))
        recorded={r["date"] for r in result["daily_load"]}
        self.assertFalse(any(set(w["missing_days"]) & recorded for w in weeks))

    def test_indoor_rest_does_not_claim_no_outdoor_training(self):
        self.a[0]["indoor"]=False
        rows=daily_history(self.a,"2040-06-01",200,days=1,
                           training_days=[{"date":"2040-06-01","status":"rest"}])
        self.assertEqual(rows[0]["tss"],0)
        self.assertIn("indoor cycling only",recent_history(rows)["scope"])

    def test_unselected_history_uses_snapshot_values_without_date_duplication(self):
        for i, meta in enumerate(self.p[:10]):
            manual={**self.w[i], "hrv_ms":120-i, "hrv_type":"RMSSD"}
            meta["sources"]["manual"]=manual
            meta["selected_sources"]={k:"manual" for k in manual if k!="date"}
            self.w[i]=manual
        result=self.build(weeks=2)
        block=result["correlations"]["前夜睡眠↔醒来日 HRV"]
        cloud=next(g for g in block["groups"]
                   if g["x_series"][0]==g["y_series"][0]=="mifitness_cloud")
        manual=next(g for g in block["groups"]
                    if g["x_series"][0]==g["y_series"][0]=="manual")
        self.assertEqual((cloud["pairs"],cloud["r"]),(14,1.0))
        self.assertEqual((manual["pairs"],manual["r"]),(10,-1.0))
        self.assertEqual(block["pairs"],14)
        self.assertGreater(sum(g["pairs"] for g in block["groups"]),block["pairs"])
        self.assertEqual(block["groups"][block["primary_group_index"]],cloud)
        coverage=next(r for r in result["health_series"]["hrv_ms"]
                      if r["series"][0]=="mifitness_cloud")
        self.assertEqual((coverage["days"],coverage["selected_days"]),(14,4))
        load=result["correlations"]["骑行负荷→次日 HRV"]
        cloud_load=next(g for g in load["groups"] if g["y_series"][0]=="mifitness_cloud")
        self.assertEqual((load["pairs"],cloud_load["pairs"]),(13,13))
        self.assertEqual(sum(s.startswith("前夜睡眠↔醒来日 HRV") for s in result["findings"]),1)

    def test_primary_uses_coverage_not_largest_correlation(self):
        for i, meta in enumerate(self.p):
            meta["sources"]["mifitness_cloud"]["hrv_ms"]=70+10*(i%2)
            if i<10:
                meta["sources"]["manual"]={**self.w[i], "hrv_ms":80+i}
        block=self.build()["correlations"]["前夜睡眠↔醒来日 HRV"]
        primary=block["groups"][block["primary_group_index"]]
        self.assertEqual(primary["pairs"],14)
        self.assertEqual(primary["x_series"][0],"mifitness_cloud")
        self.assertEqual(primary["y_series"][0],"mifitness_cloud")
        self.assertLess(abs(primary["r"]),0.2)
        self.assertTrue(any(abs(g.get("r",0))==1 for g in block["groups"]))

    def test_all_snapshots_respect_window_and_lag_even_without_merged_rows(self):
        self.w=[]
        for day in ("2040-05-31","2040-06-15"):
            self.p.append({"date":day,"sources":{"mifitness_cloud":{
                "date":day,"device":"band-a","hrv_type":"XIAOMI_OVERNIGHT",
                "hrv_ms":180,"sleep_hours":15,"resting_hr_bpm":100}}})
        result=self.build(weeks=2)
        self.assertEqual(result["health_series"]["hrv_ms"][0]["days"],14)
        block=result["correlations"]["骑行负荷→次日 HRV"]["groups"][0]
        self.assertEqual(block["pairs"],13)
        self.assertTrue(all("2040-06-01"<=p[k]<="2040-06-14"
                            for p in block["paired_dates"] for k in ("x","y")))
        self.assertTrue(all((date.fromisoformat(p["y"])-date.fromisoformat(p["x"])).days==1
                            for p in block["paired_dates"]))
        self.assertIn("不能倒推",result["time_alignment"]["load_response"])

    def test_missing_snapshot_values_do_not_borrow_merged_measurements(self):
        for meta in self.p:
            meta["sources"]["mifitness_cloud"].pop("hrv_ms")
        result=self.build()
        self.assertEqual(result["correlations"]["骑行负荷→次日 HRV"]["groups"],[])
        self.assertEqual(result["health_series"]["hrv_ms"],[])
        self.assertEqual(len(result["noncomparable_health_days"]["hrv_ms"]),14)

    def test_date_union_cannot_satisfy_per_group_minimum(self):
        for meta in self.p[7:]:
            meta["sources"]["manual"]=meta["sources"].pop("mifitness_cloud")
        block=self.build()["correlations"]["前夜睡眠↔醒来日 HRV"]
        self.assertEqual(block["pairs"],14)
        self.assertEqual([g["pairs"] for g in block["groups"]],[7,7])
        self.assertEqual(block["status"],"insufficient_comparable_pairs")
        self.assertTrue(all("r" not in g for g in block["groups"]))

    def test_service_reads_source_history_without_changing_manual_overrides(self):
        from copy import deepcopy
        import json
        from indoor_coach.service import Service
        service=Service(":memory:")
        self.addCleanup(service.store.close)
        service.store.save_wellness(self.w,"mifitness_cloud")
        overrides=[{**row,"hrv_ms":120-i,"hrv_type":"RMSSD"}
                   for i,row in enumerate(self.w[:10])]
        service.call("import_wellness",{"records":overrides})
        before=deepcopy(service.store.wellness_provenance())
        merged=deepcopy(service.store.records("wellness"))
        result=service.call("analyze_trends",{"as_of":"2040-06-14","weeks":2,"ftp":200})
        json.dumps(result,allow_nan=False)
        block=result["correlations"]["前夜睡眠↔醒来日 HRV"]
        cloud=next(g for g in block["groups"]
                   if g["x_series"][0]==g["y_series"][0]=="mifitness_cloud")
        self.assertEqual((cloud["pairs"],cloud["r"]),(14,1.0))
        self.assertEqual(result["rule_version"],"relationships-4")
        self.assertEqual(service.store.wellness_provenance(),before)
        self.assertEqual(service.store.records("wellness"),merged)
