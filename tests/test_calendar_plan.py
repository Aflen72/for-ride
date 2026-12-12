"""Calendar-aware scheduling, without real athletes or any remote writes."""
from copy import deepcopy
from datetime import timedelta

import pytest

from indoor_coach import calendar_plan, coaching, icu_calendar
from indoor_coach.planning import QUALITY, recommend
from indoor_coach.service import Service
from indoor_coach.workout_export import preview
from test_quality_planning import analysis, DAY, GOAL


def stamp(offset):
    return (DAY+timedelta(days=offset)).isoformat()


def course(offset=1, ident=71, minutes=55, watts=125, load=34, sport="Ride"):
    steps = [{"power":{"units":"w","value":watts},"duration":60*minutes}] if watts and minutes else []
    return {"date":stamp(offset),"name":"Calendar course","sport":sport,
            "event_id":ident, "duration_s":60*minutes if minutes else None, "planned_load":load,
            "workout_doc":{"steps":steps}}


def combined(*events, goal=GOAL, data=None):
    a = data or analysis("threshold")
    a["icu_calendar"] = {"workouts":list(events), "status":"success"}
    before = deepcopy(a)
    plan = recommend(a,goal=goal)
    assert a == before
    assert len({w["date"] for w in plan["week_plan"]}) == 7
    return plan


def added(p):
    return [w for w in p["week_plan"] if w.get("source")=="suggested"]


def test_anchor_spacing_budget_and_quality():
    plan = combined(course())
    fixed = plan["week_plan"][0]
    assert fixed["fixed"] and fixed["events"][0]["event_id"] == 71
    assert [w["date"] for w in added(plan)] == [stamp(4),stamp(7)]
    assert len([w for w in added(plan) if w["kind"] in QUALITY])==1
    c = plan["calendar_commitments"]
    assert plan["sessions"]==3 and c["fixed_sessions"]==1 and c["added_sessions"]==2
    assert plan["planned_minutes"]==c["added_minutes"]+55 <= plan["planning_limits"]["weekly_minutes_cap"]
    assert plan["planned_tss_proxy_range"][1] == pytest.approx(c["added_load_range"][1]+34)
    assert plan["planned_tss_proxy_range"][1] <= plan["planning_limits"]["weekly_tss_proxy_cap"]
    report = calendar_plan.human(plan)
    assert all(text in report for text in ("ICU 原课","热身","组间","冷身","补排课执行步骤"))


def test_existing_quality_uses_quality_slot_and_estimates_missing_load():
    p = combined(course(offset=4,minutes=36,watts=180,load=None))
    assert p["calendar_commitments"]["fixed_quality_sessions"]==1
    assert p["planned_intensity"]["quality_sessions"]==1
    assert not any(w["kind"] in QUALITY for w in added(p))
    assert p["quality_assessment"]["status"]=="already_scheduled"
    assert p["calendar_commitments"]["reserved_load"] == pytest.approx(48.6)
    assert p["quality_work_minutes"]==36
    assert p["planned_intensity"]["low_intensity_minutes"]+p["planned_intensity"]["other_minutes"]+36 == p["planned_minutes"]


def test_same_day_events_count_individually_and_do_not_collide():
    p = combined(course(minutes=30),course(1,72,minutes=20),course(3,73,sport="Run"))
    assert p["calendar_commitments"]["fixed_sessions"]==2
    assert len(p["week_plan"][0]["events"])==2
    assert len(added(p))<=1
    assert all(w["date"] not in (stamp(1),stamp(3)) for w in added(p))
    assert p["calendar_commitments"]["fixed_minutes"]==50
    assert p["calendar_commitments"]["reserved_load"]==68


@pytest.mark.parametrize("minutes,load", [(220,34),(55,500)])
def test_over_budget_preserves_original_without_any_top_up(minutes,load):
    p = combined(course(minutes=minutes,load=load))
    assert not added(p)
    assert p["planned_minutes"]==minutes and p["sessions"]==1
    assert "icu_exceeds_week_budget" in p["constraint_reasons"]


def test_session_cap_counts_calendar_even_if_other_days_are_available():
    p = combined(course(),goal={**GOAL,"weekly_sessions":1})
    assert not added(p) and p["unmet_sessions"]==0


def test_ambiguous_course_reserves_time_and_load():
    p = combined(course(watts=None,minutes=None,load=None))
    held = p["calendar_commitments"]
    assert held["reserved_minutes"]>0 and held["reserved_load"]>0
    assert not any(w["kind"] in QUALITY for w in added(p))
    assert p["planned_tss_proxy_range"] is None
    assert "待确认" in calendar_plan.human(p)


def test_availability_and_symptoms_preserve_reservations():
    a = analysis("threshold")
    a["subjective_recovery"]={"date":stamp(0),"status":"caution","reports":[{"limiter":"illness","recovery":"not_recovered"}]}
    availability = {str((DAY+timedelta(days=4)).isoweekday()):40}
    p = combined(course(), goal={**GOAL,"availability":availability},data=a)
    assert p["week_plan"][0]["fixed"]
    assert "icu_exceeds_day_availability" in p["constraint_reasons"]
    assert all(w["date"]==stamp(4) and w["kind"]=="easy" and w["duration_minutes"]<=40 for w in added(p))


def test_today_and_past_are_not_billed_as_future_reservations():
    p = combined(course(0,70,watts=210), course(-1,72), course(8,74), course(6,73,minutes=25))
    assert p["calendar_commitments"]["fixed_dates"]==[stamp(6)]
    assert p["calendar_commitments"]["fixed_minutes"]==25
    assert p["week_plan"][0]["kind"] not in QUALITY


@pytest.fixture
def svc(monkeypatch):
    monkeypatch.setenv("INTERVALS_API_KEY","fictional")
    s=Service(":memory:")
    s.store.put_many("activity",[{"id":str(age),"date":stamp(-age),"source":"UPLOAD",
        "sport":"VirtualRide","indoor":True,"duration_s":5400,"normalized_power_w":180 if age in (5,12) else 130}
        for age in (2,5,9,12)])
    s.call("record_checkin",{"as_of":stamp(0),"recovery":"recovered"})
    s.store.put_many("icu_calendar",[{"id":icu_calendar._scope(),"last_attempt":{"status":"success"},
        "snapshot":{"window":{"oldest":stamp(-60),"newest":stamp(20)},"workouts":[course()]}}])
    yield s
    s.store.close()


def test_consistent_daily_review_draft_and_update(svc):
    args={"as_of":stamp(0),"ftp":200}
    before=svc.store.records("icu_calendar")
    d=svc.call("daily_coach",{**args,"refresh":False,"detail":"full"})
    r=svc.call("coach_review",args)
    u=svc.call("update_coaching",args)
    assert not svc.store.proposals()
    saved=svc.call("propose_plan",args)
    p=saved["plan"]
    assert d["week_preview"]["week_plan"]==r["week_preview"]["week_plan"]==u["plan"]["week_plan"]==p["week_plan"]
    assert p["calendar_commitments"]["added_sessions"]==2
    for tool in ("daily_coach","coach_review","update_coaching","propose_plan"):
        human=svc.call(tool,{**args,**({"refresh":False} if tool=="daily_coach" else {}),"detail":"human"})
        assert "建议补排" in human["text"] and "ICU 原课" in human["text"]
    assert svc.store.records("icu_calendar")==before
    assert not svc.store.active_coach()
    assert not saved["external_write_enabled"]


def test_fixed_workouts_excluded_from_export_local_sessions_and_elapsed_slots(svc):
    args={"as_of":stamp(0),"ftp":200}
    saved=svc.call("propose_plan",args)
    payload=preview(saved,"i2345","UTC",200,selection="week")["payload"]
    assert [w["date"] for w in payload["courses"]]==[w["date"] for w in added(saved["plan"])]
    assert stamp(1) not in [w["date"] for w in payload["courses"]]
    assert preview(saved,"i2345","UTC",200,selection="next")["payload"]["courses"] == payload["courses"][:1]
    b=coaching.start(svc.store,saved,stamp(0))
    assert len(b["weeks"][0]["sessions"])==2
    assert all(s["prescription"]["date"]!=stamp(1) for s in b["weeks"][0]["sessions"])
    svc.call("record_checkin",{"as_of":stamp(1),"recovery":"recovered"})
    u=svc.call("update_coaching",{"as_of":stamp(1),"ftp":200,"apply":True})
    assert u["changes"]["budget"]["reserved_past_or_skipped_minutes"]==55
    assert u["plan"]["planned_minutes"]<=saved["plan"]["planning_limits"]["weekly_minutes_cap"]-55
    again=svc.call("update_coaching",{"as_of":stamp(1),"ftp":200})
    assert again["changes"]["budget"]["reserved_past_or_skipped_minutes"]==55


def test_failed_calendar_refresh_does_not_create_a_duplicate_week(svc):
    calendar=svc.store.records("icu_calendar")[0]
    calendar["last_attempt"]["status"]="failed"
    svc.store.put_many("icu_calendar",[calendar])
    args={"as_of":stamp(0),"ftp":200}
    assert "week_preview" not in svc.call("daily_coach",{**args,"refresh":False,"detail":"full"})
    for name in ("update_coaching","propose_plan"):
        result=svc.call(name,args)
        assert result["plan"] is None and result["status"]=="calendar_incomplete"
    assert not svc.store.proposals()
