"""One invocation for refresh, local review and the next actionable decision."""
from datetime import date
import os
from . import fueling, mifitness, coaching, calendar_plan
from .store import valid_date, number


def _fields(store, day):
    return {key:v["newest_day"] for key,v in mifitness.field_freshness(store.records("wellness"), day).items()
            if key in ("resting_hr_bpm", "hrv_ms", "sleep_hours")}


def run(service, as_of, refresh=True, ftp=None, device=None, timezone=None, include_mi=True):
    day = date.fromisoformat(valid_date(as_of))
    if type(refresh) is not bool or type(include_mi) is not bool:
        raise ValueError("refresh and include_mi must be boolean")
    if ftp is not None:
        number(ftp, 30, 700, "ftp")
    sources = {"mode":"refresh" if refresh else "cache", "before":_fields(service.store, day),
               "icu":"cache", "mi":{"status":"cache" if include_mi else "disabled"},
               "streams":{"stored":[], "failed":[]}}
    if refresh:
        sources["icu"] = "not_configured"
        if include_mi:
            repo = mifitness.repo_path()
            cloud = mifitness.config_path(repo).is_file()
            if cloud or mifitness.local_db_path(repo).is_file():
                opts = {"days":28, "as_of":as_of, "cloud":cloud}
                if device is not None:
                    opts["device"] = device
                if timezone is not None:
                    opts["timezone"] = timezone
                try:
                    result = service.call("sync_mifitness", opts)
                    sources["mi"] = {k:result[k] for k in ("status","sources","stored","reason") if k in result}
                except Exception:
                    sources["mi"] = {"status":"failed"}
            else:
                sources["mi"] = {"status":"not_configured"}
    data = service._call("prepare_analysis", {"as_of":as_of,"refresh":refresh,"ftp":ftp}, launch=sources)
    sources.update(after=_fields(service.store,day), calendar=data["icu_calendar"]["status"],
                   ftp_source=data["ftp_basis"].get("source"))
    review = coaching.review(service.store, data, as_of)
    review.update(as_of=as_of, sources=sources, ride_history=data["ride_history"], ftp_w=data.get("ftp_w"),
                  reference_window=data["reference_window"], recovery_assessment=data["recovery_assessment"],
                  training_response=data["training_response"], load=data["load"], external_write_enabled=False)
    goal = next(iter(service.store.records("goal")), None)
    calendar_plan.attach(service.store,data,as_of,review,goal)
    return support(review,data,as_of)


def support(review, analysis, as_of):
    for field in ("sleep_rhythm","difficulty_review"):
        review[field] = analysis[field]
    preview = review.get("week_preview")
    advice = (review.get("coach_guidance") or {}).get("course_fueling",[])
    extra = [r for r in advice if not preview or r["date"]==as_of]
    next_ride = review.get("next_session") or {}
    work = next_ride.get("prescription") or {}
    if (work and next_ride.get("date","")>=as_of and (not preview or next_ride["date"]==as_of)
            and next_ride.get("today_advice") not in ("easy_or_rest","rest_and_review")
            and not any(r["date"]==next_ride["date"] for r in extra)):
        item = fueling.session(next_ride["date"],work["kind"],work["duration_minutes"])
        if item:
            extra.append(item)
    review["fueling"] = sorted(extra+(preview or {}).get("fueling",[]),key=lambda r:r["date"])
    return review


def append_schedule(report, result):
    preview = result.get("week_preview")
    if preview:
        report["text"]+="\n\n"+calendar_plan.human({**preview,"fueling":result.get("fueling",[])})
    elif result.get("fueling"):
        report["text"]+="\n"+"\n".join(fueling.human(result["fueling"]))
    return report


def _pick(row, keys):
    return {k:row[k] for k in keys.split() if k in row}


def summary(result):
    small = _pick(result, "status as_of block current_week training_objective sources ftp_w reference_window "
                          "next_step external_write_enabled questions")
    calendar = result.get("icu_calendar") or {}
    small["icu_calendar"] = _pick(calendar, "status window workout_count known_planned_minutes coverage fetched_at empty_window_confirmed")
    small["icu_calendar"]["workouts"] = [_pick(c,"event_id date name duration_s paired_activity_id") for c in calendar.get("workouts", [])]
    guidance = result.get("coach_guidance") or {}
    small["coach_guidance"] = _pick(guidance, "headline reasons week_focus execution_history actual_review execution_check followup")
    small["coach_guidance"]["courses"] = [_pick(c, "date event_id action recommendation reason") for c in guidance.get("courses", [])]
    response = result.get("training_response") or result.get("progression") or {}
    small["training_response"] = _pick(response, "decision reason reference_date exposure_age_days continuity confirmed_quality_sessions questions")
    if "progression" in result:
        small["progression"] = small["training_response"]
        small["next_session"] = _pick(result.get("next_session") or {}, "date kind session_id status today_advice")
    small["recovery_assessment"] = _pick(result.get("recovery_assessment") or {}, "as_of state quality_policy weekly_factor")
    history = result.get("ride_history") or {}
    small["ride_history"] = {**_pick(history, "start end last_7d"),
        "recent":[_pick(r, "date id duration_s outcome normalized_power_w avg_hr_bpm best_w") for r in history.get("rides", [])[-4:]],
        "comparisons":history.get("comparisons", [])[-2:]}
    if result.get("week_preview"):
        small["week_preview"] = calendar_plan.compact(result["week_preview"])
    small["sleep_rhythm"] = {k:v for k,v in result.get("sleep_rhythm",{}).items() if k!="nights"}
    small["difficulty_review"] = {**_pick(result.get("difficulty_review",{}),"count coverage"),
                                  "recent":guidance.get("difficulty_notes",[])}
    small["fueling"] = fueling.compact(result.get("fueling",[]))
    small["detail"] = "summary"
    return small


def human(result):
    report = append_schedule(coaching.human(result),result)
    parts = [report["text"]]
    src = result["sources"]
    if src["mode"] == "cache":
        parts.append("本次读取本地缓存。")
    if src["icu"] in ("failed","partial"):
        parts.append("ICU 活动刷新不全，复盘仅统计已读取的活动。")
    if src["calendar"] in ("failed","window_not_covered") or src["calendar"]=="not_synced" and os.environ.get("INTERVALS_API_KEY"):
        parts.append("课程日历未更新，已有课以最近一次快照为准。")
    if src["mi"]["status"] == "failed":
        parts.append("小米健康本次同步失败，按已保存的健康记录判断。")
    elif any(src["after"].get(k) and src["after"][k]<result["as_of"] for k in ("hrv_ms","sleep_hours","resting_hr_bpm")):
        stale = [f"{title}更新至 {src['after'][k]}" for k,title in (("sleep_hours","睡眠"),("hrv_ms","HRV"),("resting_hr_bpm","静息心率"))
                 if src["after"].get(k) and src["after"][k]<result["as_of"]]
        parts.append("，".join(stale)+"，未作为今日值。")
    report["text"] = "\n\n".join(parts)
    return report
