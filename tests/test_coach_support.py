"""Synthetic histories. No real athlete, server, calendar, or targets."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import pytest

from indoor_coach import course_history, difficulty, feedback, fueling, recovery, sleep_rhythm
from indoor_coach.protocols import validate_goal
from indoor_coach.planning import recommend
from test_course_history import course, activity, stream
from test_daily_coach import svc, day, daily, calendar
from test_recovery import analysis, DAY, GOAL, stamp, rows


def batch(nights):
    records, times = [], {}
    for n,hour,minutes in nights:
        end = datetime.fromisoformat(day(n)).replace(tzinfo=timezone.utc)+timedelta(minutes=minutes)
        start = end-timedelta(hours=hour)
        records.append({"date":day(n),"device":"wrist","sleep_hours":hour,"bedtime":start.strftime("%H:%M")})
        times[day(n)] = {"start":start.isoformat(),"end":end.isoformat()}
    return {"context":{"cloud":{"sleep_sessions":times}},"device":"wrist","timezone":"UTC",
            "status":"success","sources":{"cloud":{"status":"success"}},
            "records":{"mifitness_cloud":records},"extras":[],"oldest":records[0]["date"],"newest":records[-1]["date"]}


def sync(svc, nights):
    data = batch(nights)
    with patch("indoor_coach.mifitness.collect",return_value=data):
        result = svc.call("sync_mifitness",{"days":len(nights),"as_of":day(nights[-1][0]),"device":"wrist"})
        assert result["stored"]==len(nights)


def test_sleep_separate_windows_midnight_gaps_naps_and_rewrites(svc):
    sync(svc,[(-5,8,470),(-4,8,490)])
    sync(svc,[(-2,5,480),(-1,9,480),(0,8,480)])
    sync(svc,[(0,8,480)])
    assert len(svc.store.records("sleep_episode"))==5
    r = sleep_rhythm.build(svc.store,day(0))
    assert r["observed"]==5 and r["timing"]["start"]["pairs"]==3
    assert r["timing"]["wake"]["median_shift_min"]==0
    assert r["week"]["shortfall_hours"]==2
    assert r["short_then_long_dates"]==[day(-1)] and not r["persistent_short"]
    t = sleep_rhythm.build(svc.store,day(-4))["timing"]["start"]
    assert (t["median_clock"],t["median_shift_min"])==("00:00",20)
    assert not sleep_rhythm.build(svc.store,day(1))["current"]
    assert sleep_rhythm.build(svc.store,day(0),8)["week"]["shortfall_hours"]==3


def test_sleep_rejects_cross_device_and_invalid_clock(svc):
    data=batch([(-1,8,480),(0,8,480)])
    pair=data["context"]["cloud"]["sleep_sessions"][day(0)]
    pair["end"]=day(1)+"T09:00:00+00:00"
    assert len(sleep_rhythm.episodes(data))==1
    svc.store.save_wellness([*data["records"]["mifitness_cloud"],
                             {"date":day(1),"device":"new","sleep_hours":5}],"mifitness_cloud")
    r=sleep_rhythm.build(svc.store,day(1))
    assert r["observed"]==1 and not r["persistent_short"]
    assert r["timing"]["wake"]["pairs"]==0
    with pytest.raises(ValueError):
        validate_goal({"sleep_target_hours":25})


def test_one_short_night_or_irregular_clock_does_not_reduce_week(svc):
    changes={0:{"sleep_hours":5}}
    svc.store.save_wellness(rows(changes),"mifitness_cloud")
    a=analysis(changes)
    a["sleep_rhythm"]=sleep_rhythm.build(svc.store,stamp())
    a["sleep_rhythm"]["recent_midpoint_shift_dates"]=[stamp(1),stamp()]
    decision=recovery.assess(a,DAY)
    assert decision["state"]=="isolated_signal" and decision["weekly_factor"]==1
    assert decision["current_domains"]==["sleep"] and not decision["persistent_domains"]
    assert recommend(a,goal=GOAL)["planned_minutes"]==recommend(analysis(),goal=GOAL)["planned_minutes"]


def test_mild_repeated_deficit_is_one_domain_and_needs_corroboration(svc):
    for other in (False,True):
        changes={n:{"sleep_hours":6.25,"resting_hr_bpm":61 if other else 50} for n in range(3)}
        svc.store.save_wellness(rows(changes),"mifitness_cloud")
        a=analysis(changes)
        a["sleep_rhythm"]=sleep_rhythm.build(svc.store,stamp())
        assert a["sleep_rhythm"]["persistent_short"]
        decision=recovery.assess(a,DAY)
        assert decision["persistent_domains"].count("sleep")==1
        assert (decision["weekly_factor"]<1)==other


def test_fueling_boundaries_and_alternative_dose():
    assert fueling.session(day(0),"rest",50) is None
    assert fueling.session(day(0),"endurance",44)["carbs_g_total"] is None
    assert fueling.session(day(0),"quality",75)["carbs_g_per_hour"] is None
    assert fueling.session(day(0),"threshold",90)["carbs_g_total"]==[45,90]
    assert fueling.session(day(0),"endurance",180)["carbs_g_total"]==[90,180]
    original={"event_id":12,"date":day(0),"profile":{"kind":"quality","duration_minutes":90},
              "action":"easy","suggested_workout":{"kind":"endurance","duration_minutes":35}}
    assert fueling.for_course(original)["minutes"]==35
    assert fueling.for_course({**original,"action":"review_completed"}) is None


def test_calendar_plus_new_sessions_has_one_fuel_entry_per_ride(svc):
    calendar(svc,[course(),course(333,day(2),None)])
    result=daily(svc)
    items=result["fueling"]
    assert sum(f["event_id"]==333 for f in items)==1
    assert all(f["kind"]!="rest" for f in items)
    assert daily(svc,detail="summary")["fueling"]==fueling.compact(items)
    assert daily(svc,detail="human")["text"].count("**骑行补给**")==1
    assert result["difficulty_review"]["count"]==0


@pytest.mark.parametrize("text",["明天打算空腹骑，骑中补了20g糖","没有口渴，也没腿软","如果腿软要补糖吗？",
                                   "骑后喝了400毫升水","骑行中没喝运动饮料","不是空腹骑，骑中每小时补了20g糖"])
def test_no_invented_consumption_or_symptoms(text):
    assert feedback.parse(text)=={"notes":text}


def test_optional_literal_report_and_validation(svc):
    text="今天没吃晚饭就骑了，第二组开始腿软，骑中补了35克碳水，喝水450毫升。"
    r=svc.call("record_feedback",{"as_of":day(0),"text":text})
    assert r["recorded"]
    assert r["feedback"]=={"notes":text,"pre_ride_meal":"missed_meal","leg_fatigue":True,
                           "during_carbs_g":35,"during_fluids_ml":450}
    ev=daily(svc)["difficulty_review"]["events"][0]
    assert ev["reason"]=="reported_difficulty" and "进食" in ev["support"][0]
    fb=feedback.parse("训练前吃了两个香蕉，骑行中喝了一瓶运动饮料")
    assert fb["pre_ride_meal"]=="fed" and fb["sports_drink"] and "during_carbs_g" not in fb
    for bad in ({"during_carbs_g":True},{"heat":1},{"during_fluids_ml":-1},{"pre_ride_meal":"guess"}):
        with pytest.raises(ValueError):
            course_history.validate_feedback(bad,None,day(1))


def test_measured_fade_with_hr_and_earlier_success(svc):
    new=course(602,day(2),"new")
    for step in new["workout_doc"]["steps"]:
        if step.get("intensity")=="interval":
            step["power"]["value"]=270
    calendar(svc,[course(),new])
    samples=stream(new)
    raw=samples["streams"]
    raw["watts"][1920:2400]=[216]*480
    raw["heartrate"]=[145]*len(raw["time"])
    raw["heartrate"][1920:2400]=[156]*480
    svc.store.put_many("activity",[activity("new",day(2))])
    svc.store.put_many("activity_stream",[samples])
    r=daily(svc,3)
    event=r["difficulty_review"]["events"][0]
    assert event["reason"]=="higher_target_fade"
    assert event["comparison"]["prior_verified"]["date"]==day(0)
    assert event["comparison"]["last_vs_first_pct"]==-20
    assert [b["hr_bpm"] for b in event["blocks"]]==[145,145,156]
    raw["heartrate"]=raw["heartrate"][:80]
    svc.store.put_many("activity_stream",[samples])
    assert all(b["hr_bpm"] is None for b in daily(svc,3)["difficulty_review"]["events"][0]["blocks"])
    raw["time"]=[]
    svc.store.put_many("activity_stream",[samples])
    assert daily(svc,3)["difficulty_review"]["count"]==0


def test_reported_swap_and_external_limits_do_not_imply_failure(svc):
    svc.store.put_many("activity",[activity("free",day(1))])
    assert daily(svc,1)["difficulty_review"]["count"]==0
    svc.call("record_feedback",{"as_of":day(1),"activity_id":"free","text":"太难了，换成了别的路线"})
    e=daily(svc,1)["difficulty_review"]["events"][0]
    assert e["reason"]=="substitution" and not e["blocks"] and "during_carbs_g" not in e["observations"]
    svc.call("record_feedback",{"as_of":day(1),"activity_id":"free","text":"设备故障"})
    assert daily(svc,1)["difficulty_review"]["events"][0]["reason"]=="reported_equipment"


def test_baseline_uses_hidden_same_stream_history_and_excludes_future(svc):
    sync(svc,[(n,8,480) for n in range(-7,2)])
    svc.store.save_wellness([{"date":day(n),"sleep_hours":5,"device":"other"} for n in range(-7,0)],"manual")
    svc.call("record_feedback",{"as_of":day(0),"activity_id":"ride-1","text":"太难了"})
    result=daily(svc,1)
    e=result["difficulty_review"]["events"][0]
    m=e["context"]["wake_day"]["sleep_hours"]
    assert (m["n"],m["prior_14d_median"])==(7,8)
    copy=deepcopy(result)
    copy["ride_history"]["rides"][0]["start_local"]=day(0)+"T03:25:00"
    assert not difficulty.build(svc.store,copy,day(1))["events"][0]["context"]["wake_day"]


def test_existing_activity_fields_prefer_local_feedback_and_do_not_guess(svc):
    from indoor_coach.icu import normalize_activity
    base={"id":"ride-1","start_date_local":day(0)+"T10:20:00","type":"VirtualRide",
          "source":"UPLOAD","moving_time":2700,"icu_weighted_avg_watts":195,
          "carbs_used":180,"session_rpe":480}
    for extras in ({},{"icu_rpe":100,"carbs_ingested":-30},
                   {"source":"STRAVA","icu_rpe":7,"carbs_ingested":18},
                   {"source":None,"icu_rpe":7,"carbs_ingested":18}):
        assert not course_history.activity_report(normalize_activity({**base,**extras}))
    row=normalize_activity({**base,"carbs_ingested":32,"icu_rpe":7})
    svc.store.put_many("activity",[row])
    r=daily(svc)
    assert r["ride_history"]["rides"][0]["feedback"]=={"rpe":7,"during_carbs_g":32}
    assert r["course_execution"]["sessions"][0]["feedback"]["rpe"]==7
    assert "rpe" not in r["training_response"]["questions"]
    assert r["difficulty_review"]["coverage"]["during_carbs_g"]==1
    svc.call("record_feedback",{"as_of":day(0),"activity_id":"ride-1","text":"RPE 8，骑中补了25g糖"})
    assert daily(svc)["course_execution"]["sessions"][0]["feedback"]["during_carbs_g"]==25
    assert daily(svc)["ride_history"]["rides"][0]["feedback"]["rpe"]==8
    assert svc.store.records("activity")[0]["carbs_ingested"]==32


def test_plan_mentioned_in_actual_swap_not_future(svc):
    reply=svc.call("record_feedback",{"as_of":day(0),"activity_id":"ride-1","text":"原计划做间歇，太难了，改骑了别的路线"})
    assert reply["outcome"]=="substituted" and reply["feedback"]["difficulty"]=="too_hard"
