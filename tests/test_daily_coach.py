"""End-to-end coaching behaviours. All athletes, workouts and dates are synthetic."""
import asyncio
from datetime import date, timedelta, datetime, timezone
import json
import os
from unittest.mock import patch

import pytest

from indoor_coach import coaching, icu_calendar, mifitness_worker, ride_history
from indoor_coach.service import Service
from test_course_history import DAY, FTP, course, activity, stream
from test_coaching import plan


def day(n):
    return (date.fromisoformat(DAY)+timedelta(days=n)).isoformat()


@pytest.fixture
def svc():
    with patch.dict(os.environ, {"INTERVALS_API_KEY":"test-credential"}):
        service = Service(":memory:")
        service.store.put_many("activity", [activity()])
        service.store.put_many("activity_stream", [stream(course())])
        calendar(service, [course()])
        yield service
        service.store.close()


def calendar(s, events):
    s.store.put_many("icu_calendar", [{"id":icu_calendar._scope(),
        "snapshot":{"window":{"oldest":day(-20),"newest":day(80)}, "workouts":events},
        "last_attempt":{"status":"success"}}])


def daily(s, i=1, detail="full"):
    return s.call("daily_coach", {"as_of":day(i),"ftp":FTP,"refresh":False,"detail":detail})


def test_offline_review_includes_unpaired_rides_and_small_summary(svc):
    svc.store.put_many("activity", [activity("free", day(1))])
    with patch("indoor_coach.service.ICUClient.from_env", side_effect=AssertionError), \
            patch("indoor_coach.mifitness.collect", side_effect=AssertionError):
        result = daily(svc)
        small = daily(svc, detail="summary")
        human = daily(svc, detail="human")
    assert result["ride_history"]["last_7d"]["count"] == 2
    assert result["training_response"]["confirmed_quality_sessions"] == 1
    assert len(json.dumps(small)) < len(json.dumps(result))*.6
    assert small["training_response"]["decision"] == "repeat"
    assert "3×8" in human["text"] and day(1) in human["text"]
    assert svc.store.active_coach() is None
    assert not result["external_write_enabled"]


def test_launch_degrades_independently_and_failed_calendar_never_becomes_free_week(svc):
    with patch("indoor_coach.service.icu_calendar.fetch", return_value={}), \
         patch("indoor_coach.service.ICUClient.from_env", side_effect=ValueError("private")), \
         patch("indoor_coach.mifitness.config_path") as config, \
         patch("indoor_coach.mifitness.collect", side_effect=RuntimeError("private")):
        config.return_value.is_file.return_value=True
        svc.store.put_many("icu_calendar",[{"id":icu_calendar._scope(),"last_attempt":{"status":"failed"}}])
        result = svc.call("daily_coach",{"as_of":day(1),"ftp":FTP,"detail":"full"})
    assert result["sources"]["mi"]["status"] == result["sources"]["icu"] == "failed"
    assert "private" not in json.dumps(result)
    assert "week_preview" not in result


def test_one_baseline_for_prepare_review_and_daily(svc):
    args = {"as_of":day(10),"ftp":FTP}
    a = svc.call("prepare_analysis",{**args,"history_days":28,"refresh":False})
    b = svc.call("coach_review",args)
    c = daily(svc,10)
    assert a["reference_window"] == b["reference_window"] == c["reference_window"]
    assert a["reference_window"]["start"] == day(3)
    assert svc.call("analyze",{**args,"history_days":28})["reference_window_days"] == 28


@pytest.mark.parametrize("age", [21,22,29,34])
def test_verified_dose_survives_report_boundaries_with_continuity(svc, age):
    svc.store.put_many("activity", [{**activity(str(n),day(n)), "normalized_power_w":FTP} for n in (7,16,21,28,33)])
    d = daily(svc,age)["training_response"]
    assert d["decision"] == "repeat" and d["reference_date"] == DAY
    assert d["target"]["prescription"]["dose"] == "recorded"
    if age > 21:
        assert d["continuity"]["supported"]
        assert all(x <= day(age) for x in d["continuity"]["recent_challenging_days"])


def test_interruption_cannot_earn_progression(svc):
    d = daily(svc,33)["training_response"]
    assert d["decision"] == "hold" and not d["continuity"]["supported"]
    assert d["confirmed_quality_sessions"] == 1


def test_uniqueness_scope_and_report_dates(svc):
    svc.store.put_many("activity", [activity("a",day(2)),activity("b",day(2))])
    args = {"as_of":day(3), "text":"昨天改骑了另一条路线，原课难度太高，RPE 8，今天已恢复"}
    choice = svc.call("record_feedback",args)
    assert not choice["recorded"] and len(choice["candidates"]) == 2
    assert not svc.store.records("ride_feedback")
    result = svc.call("record_feedback",{**args,"activity_id":"b","event_id":999})
    assert result["outcome"] == "substituted" and not result["course_verified"]
    assert result["feedback"]["rpe"] == 8 and result["feedback"]["difficulty"] == "too_hard"
    assert coaching.subjective_context(svc.store,day(3))["status"] == "reported_recovered"
    assert not any(r["feedback"] for r in daily(svc,2)["ride_history"]["rides"])
    assert daily(svc,3)["training_response"]["confirmed_quality_sessions"] == 1
    with patch.dict(os.environ,{"INTERVALS_API_KEY":"other"}):
        assert not any(r["feedback"] for r in daily(svc,3)["ride_history"]["rides"])
    with pytest.raises(ValueError):
        svc.call("record_feedback", {"as_of":day(1),"activity_id":"b","text":"RPE 2"})


def test_substitution_overrides_automatic_link_without_writing_activity(svc):
    before = svc.store.records("activity")
    svc.call("record_feedback",{"as_of":day(1),"ride_date":DAY,"text":"改骑了别的课，难度太高"})
    d = daily(svc)
    assert d["course_execution"]["sessions"][0]["status"] == "substituted"
    assert d["training_response"]["confirmed_quality_sessions"] == 0
    assert before == svc.store.records("activity")


def test_current_checkin_and_icu_confirmation(svc):
    svc.call("record_feedback",{"as_of":day(1),"event_id":101,"outcome":"completed","text":"RPE 7，难度合适"})
    result = svc.call("record_feedback",{"as_of":day(1),"text":"今天还没恢复"})
    assert result["stored"] == 1
    review = daily(svc)
    assert review["recovery_assessment"]["state"] == "acute_concern"
    assert review["training_response"]["recent_execution_feedback"]["feedback"]["rpe"] == 7


def test_local_session_feedback(svc):
    p = svc.store.proposal(plan(DAY))
    b = coaching.start(svc.store,p,DAY)
    session = b["weeks"][0]["sessions"][0]
    stamp = session["prescription"]["date"]
    svc.store.put_many("activity",[activity("local",stamp)])
    r = svc.call("record_feedback",{"session_id":session["id"],"activity_id":"local","as_of":stamp,
                                     "text":"难度合适，RPE 6","outcome":"completed"})
    assert r["recorded"] and r["revision"] == 2


def test_power_windows_use_elapsed_seconds_and_reject_gaps():
    def best(times, watts):
        return ride_history.sustained({"sampling":"native","streams":{"time":times,"watts":watts}})
    t = [0,1]+list(range(10,301,10))
    assert best(t,[400]+[100]*(len(t)-1))["5"] == 101
    assert best([0]+list(range(11,312,10)),[100]*32) == {"5":100}
    assert best([0,11]+list(range(20,301,10)),[100]*31) == {}
    assert best([0,1,1],[100,100,100]) == {}
    assert not ride_history.sustained({"sampling":"legacy"})


def test_link_health_only_with_same_series_and_no_future_data(svc):
    svc.store.put_many("activity",[activity("peer",day(2))])
    svc.store.put_many("activity_stream",[stream(course(102,day(2),"peer"))])
    svc.store.save_wellness([{"date":day(i),"device":"B" if i==2 else "A","sleep_hours":7+i*.1} for i in range(4)],"mifitness_cloud")
    ledger = daily(svc,2)["ride_history"]
    assert ledger["comparisons"][0]["pre_ride_change"] == {}
    assert ledger["rides"][-1]["next_wake"] == {}
    assert ledger["rides"][0]["overnight_change"]["sleep_hours"] == .1


def test_endurance_specific_cues_and_correct_volume(svc):
    c = course(105,day(2),None)
    c.update(duration_s=2100,workout_doc={"steps":[{"duration":2100,"power":{"value":145,"units":"w"}}]})
    calendar(svc,[course(),c])
    svc.call("record_feedback",{"as_of":day(1),"text":"今天恢复正常"})
    g = daily(svc)["coach_guidance"]
    assert "145 W" in g["headline"]
    assert "最后一组" not in g["execution_check"] and "后半程" in g["execution_check"]
    assert "45.0 分钟" in "".join(g["reasons"])


def test_resting_hr_explicit_last_valid_only():
    class Adapter:
        async def _fetch_key(self,key,*args):
            assert key=="resting_heart_rate"
            return [{"bpm":b,"time":t} for b,t in [(48,1),(51,3),(0,4),(50,2)]]
        def _parse_value(self,item):
            return item
        def _timestamp_to_datetime(self,stamp,offset):
            return datetime(2040,5,2,stamp,tzinfo=timezone.utc)
    data = {"records":[{"date":DAY,"sleep_hours":7}],"invalid_field_counts":{},"invalid_fields":0}
    r = asyncio.run(mifitness_worker.add_resting_hr(data,Adapter(),1,date.fromisoformat(DAY),"UTC"))
    assert r["records"]==[{"date":DAY,"sleep_hours":7,"resting_hr_bpm":51}]
    assert r["invalid_fields"]==1


def test_local_substitution_has_no_prescription_credit(svc):
    b = coaching.start(svc.store,svc.store.proposal(plan(DAY)),DAY)
    session = b["weeks"][0]["sessions"][0]
    stamp = session["prescription"]["date"]
    svc.store.put_many("activity",[activity("alternative",stamp)])
    svc.call("record_feedback",{"session_id":session["id"], "as_of":stamp, "ride_date":stamp,
                                "text":"原课难度太高，改骑了新路线"})
    r = svc.call("coach_review",{"as_of":stamp,"ftp":FTP})
    assert r["sessions"][0]["status"] == "substituted"
    assert r["current_week"]["confirmed_sessions"] == 0
    assert r["ride_history"]["rides"][-1]["outcome"]=="substituted"


def test_fixed_course_is_never_padded_and_load_cap_does_not_shorten_efforts(svc):
    from indoor_coach.planning import _schedule
    p = daily(svc)["training_response"]["target"]["prescription"]
    p["steps"][0]["duration_minutes"] += .5
    p["duration_minutes"] += .5
    dates = [date.fromisoformat(day(i)) for i in range(1,8)]
    for cap in (None, 72, 25):
        week,_ = _schedule(FTP,dates,[120]*7,210,3,[],p["kind"],"recorded",None,cap,False,prescription=p)
        quality = [w for w in week if w["kind"]==p["kind"]]
        if cap is None:
            assert quality
        if quality:
            assert quality[0]["duration_minutes"] == p["duration_minutes"]
            assert [s["duration_minutes"] for s in quality[0]["steps"]] == [s["duration_minutes"] for s in p["steps"]]


def test_free_ride_fatigue_then_dated_recovery(svc):
    svc.store.put_many("activity",[activity("free",day(2))])
    svc.call("record_feedback",{"as_of":day(2),"activity_id":"free","feedback":{"limiter":"fatigue"}})
    assert daily(svc,2)["training_response"]["decision"] == "hold"
    svc.call("record_feedback",{"as_of":day(3),"activity_id":"free","text":"今天恢复正常"})
    assert daily(svc,3)["training_response"]["decision"] == "repeat"


def test_refresh_queries_once_and_preserves_calendar(svc):
    calls = []
    original = svc.call
    def call(name, args):
        calls.append(name)
        if name=="sync_mifitness":
            return {"status":"success"}
        if name=="sync_icu":
            return {"status":"success"}
        if name=="sync_streams":
            return {"stored":[],"failed":[]}
        return original(name,args)
    calendar(svc,[course(),course(202,day(3),None)])
    with patch.object(svc,"call",side_effect=call), patch("indoor_coach.service.ICUClient.from_env"), \
         patch("indoor_coach.mifitness.config_path"),patch("indoor_coach.service.icu_calendar.fetch") as fetch:
        result = svc.call("daily_coach",{"as_of":day(1),"ftp":FTP,"detail":"full"})
    assert calls.count("sync_icu")==calls.count("sync_mifitness")==calls.count("sync_streams")==1
    assert fetch.call_count==1
    assert result["week_preview"]["calendar_commitments"]["fixed_sessions"]==1
    assert result["week_preview"]["week_plan"][1]["events"][0]["event_id"]==202
    assert result["icu_calendar"]["workouts"][0]["event_id"]==202
