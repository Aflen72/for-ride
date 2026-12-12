"""Persistent coaching: prescriptions, confirmed execution, feedback and bounded revisions.

All thresholds here are explainable product heuristics, not validated physiological
cutoffs. Activity records and goals are read-only inputs to this module.
"""
from copy import deepcopy
from datetime import date, timedelta
import hashlib
import math

from .planning import QUALITY, recommend, workout, _tss_range
from . import icu_calendar, coach_guidance, course_history, calendar_plan
from .execution import interval_execution
from .protocols import PROTOCOLS
from .store import valid_date, number
from .training import exclusion
from .recovery import assess as assess_recovery

VERSION = "coaching-5"
FAMILIES = {v["kind"]: k for k, v in PROTOCOLS.items() if v["kind"] in QUALITY}
FEEDBACK_FIELDS = course_history.FEEDBACK_FIELDS
LABELS = {"tempo": "甜点", "threshold": "阈值", "quality": "短间歇",
          "endurance": "耐力", "easy": "轻松", "rest": "休息"}
DECISIONS = {"initial": "初始定位", "repeat": "重复巩固", "progress": "小幅进阶",
             "hold": "暂缓进阶", "regress": "降低剂量"}


def _day(value):
    return date.fromisoformat(valid_date(value))


def _all_sessions(block):
    return [s for w in block["weeks"] for s in w["sessions"]]


def _eligible(store, as_of):
    return course_history.eligible(store, as_of)


def _sessions(block_id, number_, plan):
    return [{"id": f"{block_id}:w{number_}:{w['date']}", "prescription": deepcopy(w),
             "status": "planned", "activity_id": None, "feedback": {},
             "ftp_w": plan["ftp_basis"]["watts"]}
            for w in plan["week_plan"] if w["kind"] != "rest" and not w.get("fixed")]


def start(store, proposal, as_of, weeks=4):
    _day(as_of)
    if type(weeks) is not int or not 1 <= weeks <= 12:
        raise ValueError("weeks must be 1..12")
    if proposal.get("payload_withheld") or not proposal.get("plan"):
        raise ValueError("usable proposal required")
    existing = store.active_coach()
    if existing:
        if existing["proposal_id"] == proposal["id"]:
            return existing
        raise ValueError("an active coaching block already exists; review or end it first")
    plan = proposal["plan"]
    days = [w["date"] for w in plan["week_plan"]]
    if not days or days[0] != (_day(as_of)+timedelta(days=1)).isoformat():
        raise ValueError("start requires a fresh proposal for the next seven days")
    ident = hashlib.sha256((proposal["id"]+as_of).encode()).hexdigest()[:20]
    if store.coach_block(ident):
        raise ValueError("this proposal was already used for a closed block; generate a new proposal")
    block = {"id": ident, "revision": 0, "status": "active", "version": VERSION,
             "proposal_id": proposal["id"], "created_as_of": as_of,
             "start": days[0], "end": (_day(days[0])+timedelta(days=weeks*7-1)).isoformat(),
             "goal_at_start": deepcopy(plan["goal"]),
             "weeks": [{"number": 1, "start": days[0], "end": days[-1], "proposal_id": proposal["id"],
                        "plan": deepcopy(plan), "budget": deepcopy(plan["planning_limits"]), "sessions": _sessions(ident, 1, plan)}],
             "last_change": {"as_of": as_of, "reason": "activate_local_plan"}}
    store.save_coach(block)
    return block


def record(store, session_id, as_of, outcome=None, activity_id=None, feedback=None):
    _day(as_of)
    block = store.active_coach()
    if not block:
        raise ValueError("start_coaching first")
    if as_of < block["last_change"]["as_of"]:
        raise ValueError("as_of predates the latest coaching change")
    session = next((s for s in _all_sessions(block) if s["id"] == session_id), None)
    if not session:
        raise ValueError("session not found in active block")
    if outcome not in (None, "completed", "substituted", "skipped", "unconfirmed"):
        raise ValueError("outcome must be completed, substituted, skipped or unconfirmed")
    if feedback is not None and (not isinstance(feedback, dict) or set(feedback)-FEEDBACK_FIELDS):
        raise ValueError("unsupported feedback fields")
    previous = deepcopy(session)
    if outcome == "unconfirmed":
        if activity_id is not None or feedback:
            raise ValueError("unconfirm separately before supplying a corrected match")
        session.update(status="planned", activity_id=None, feedback={})
    else:
        if activity_id is not None:
            if outcome not in (None, "completed", "substituted"):
                raise ValueError("skipped sessions cannot bind an activity")
            if session["activity_id"] and session["activity_id"] != activity_id:
                raise ValueError("unconfirm the previous match before replacing it")
            activities = _eligible(store, as_of)
            if activity_id not in activities:
                raise ValueError("eligible measured activity on or before as_of required")
            activity = activities[activity_id]
            if not block["start"] <= activity["date"] <= block["end"]:
                raise ValueError("activity outside coaching block")
            if any(s["id"] != session_id and s["activity_id"] == activity_id for s in _all_sessions(block)):
                raise ValueError("activity already linked to another session")
            session.update(status=outcome or (session["status"] if session["activity_id"] else "completed"),
                           activity_id=activity_id)
        if outcome in ("completed","substituted"):
            if not session["activity_id"]:
                raise ValueError("confirmed measured activity required")
            if previous["status"] != outcome:
                session["feedback"] = {}
            session["status"] = outcome
        if outcome == "skipped":
            if session["activity_id"]:
                raise ValueError("unconfirm the activity before marking skipped")
            session["status"] = "skipped"
        if feedback:
            session["feedback"].update(feedback)
        fb = session["feedback"]
        if session["status"] == "planned" and fb:
            raise ValueError("confirm a completed or skipped session before recording feedback")
        if session["status"] == "skipped" and fb.get("limiter", "none") == "none":
            raise ValueError("skipped sessions require a limiter")
        course_history.validate_feedback(fb, _eligible(store, as_of).get(session["activity_id"]), as_of)
    if session == previous:
        return block
    session["reported_as_of"] = as_of
    block["last_change"] = {"as_of": as_of, "reason": "athlete_report", "session_id": session_id}
    store.save_coach(block)
    return block



def _evaluate(session, activities, streams, as_of, reserved):
    p, fb = session["prescription"], session["feedback"]
    activity = activities.get(session["activity_id"])
    fb = {**course_history.activity_report(activity), **fb}
    result = {"session_id": session["id"], "date": p["date"], "kind": p["kind"],
              "status": session["status"], "prescription": p, "feedback": fb,
              "activity_id": session["activity_id"], "actual": None,
              "reported_as_of": session.get("reported_as_of")}
    if session["status"] in ("completed","substituted") and activity is None:
        result.update(status="needs_verification", interpretation="Previously linked activity is unavailable or no longer eligible.")
    elif activity:
        result["actual"] = {"date": activity["date"], "duration_minutes": activity["duration_s"]/60,
                            "normalized_power_w": activity.get("normalized_power_w"),
                            "duration_difference_minutes": activity["duration_s"]/60-p["duration_minutes"]}
        if session["status"]=="substituted":
            result["interpretation"] = "Athlete reported a substitute ride."
            return result
        result["interval_execution"] = interval_execution(session, activity, streams.get(activity["id"]))
        result["interpretation"] = "A recorded ride is not proof of completing its prescribed work bouts."
    elif session["status"] == "planned" and p["date"] <= as_of:
        candidates = [a["id"] for a in activities.values() if a["date"] == p["date"] and a["id"] not in reserved]
        result.update(status="match_pending" if len(candidates) == 1 else "ambiguous" if candidates else "due_today" if p["date"] == as_of else "unconfirmed",
                      candidate_activity_ids=candidates,
                      interpretation="Confirm the ride or a skipped session; absence of a match is not failed training.")
    return result


def continuity(activities, after, as_of, ftp):
    """Training between prescriptions keeps a dose relevant, never earns an increase."""
    days = sorted({_day(a["date"]) for a in activities.values()
                   if after < a["date"] <= as_of and a["duration_s"] >= 600})
    timeline = [_day(after), *days, _day(as_of)]
    gap = max((b-a).days for a,b in zip(timeline, timeline[1:]))
    recent = [a for a in activities.values() if after < a["date"] <= as_of
              and (_day(as_of)-_day(a["date"])).days <= 14 and a["duration_s"] >= 600]
    challenging = [a for a in recent if ftp and (a.get("normalized_power_w") or a.get("avg_power_w") or 0) >= .85*ftp]
    return {"observed_days":len(days), "largest_gap_days":gap,
            "recent_challenging_days":sorted({a["date"] for a in challenging}),
            "supported":len(days)>=2 and gap<=14 and bool(challenging)}


def progression(reports, as_of, ftp, subjective=None, activities=None):
    """Two comparable completed exposures and response, never a high NP alone."""
    concerns = [r for r in reports if r["status"] in ("completed", "skipped", "attempted", "substituted", "observed")
                and (r["feedback"].get("limiter") in ("illness", "pain")
                     or r["feedback"].get("recovery") == "not_recovered"
                     or r["feedback"].get("limiter") == "fatigue"
                        and (r["status"] == "skipped" or r["kind"] not in QUALITY))]
    def concern_day(r):
        return (r["feedback"].get("recovery_date") if r["feedback"].get("recovery") == "not_recovered" else None) or (r.get("actual") or {}).get("date") or r.get("reported_as_of") or r["date"]
    if concerns:
        concern = max(concerns, key=concern_day)
        concern_date = concern_day(concern)
        recovered_later = (subjective or {}).get("date", "") > concern_date and (subjective or {}).get("status") == "reported_recovered"
        recovered_later = recovered_later or any(r["feedback"].get("recovery") == "recovered"
            and r["feedback"].get("recovery_date", "") > concern_date for r in reports)
        if not recovered_later and (_day(as_of)-_day(concern_date)).days <= 28:
            return {"decision":"hold", "reason":"recovery_or_symptom_concern", "target":None,
                    "concern_type":"symptoms" if concern["feedback"].get("limiter") in ("illness","pain") else "fatigue",
                    "supporting_sessions":[concern["session_id"]], "questions":[],
                    "next_step":"Record current recovery before executing or progressing the next conditional quality session."}
    completed = [r for r in reports if r["kind"] in QUALITY and r["status"] == "completed" and r["actual"]]
    completed.sort(key=lambda r: (r["actual"]["date"], r["session_id"]))
    if not completed:
        return {"decision": "initial", "reason": "no_confirmed_prescribed_quality",
                "target": None, "supporting_sessions": [], "questions": []}
    latest = completed[-1]
    p, fb = latest["prescription"], latest["feedback"]
    target = {"protocol": FAMILIES[p["kind"]], "dose": p.get("dose") or "standard",
              "progression_level": p.get("progression_level", 0)}
    if p.get("dose") == "recorded":
        target["prescription"] = deepcopy(p)
    base = {"target": target, "current_target":deepcopy(target), "supporting_sessions": [latest["session_id"]], "questions": []}
    age = (_day(as_of)-_day(latest["actual"]["date"])).days
    base.update(reference_date=latest["actual"]["date"], exposure_age_days=age)
    if age > 21:
        base["continuity"] = continuity(activities or {}, latest["actual"]["date"], as_of, ftp)
        if not base["continuity"]["supported"]:
            return {**base, "decision":"hold", "reason":"recheck_after_training_gap"}
    currently_recovered = (subjective or {}).get("date") == as_of and (subjective or {}).get("status") == "reported_recovered"
    if age <= 28 and ((fb.get("limiter") in ("illness", "pain") and fb.get("recovery") != "recovered") or fb.get("recovery") == "not_recovered"):
        if currently_recovered and as_of > fb.get("recovery_date", latest["actual"]["date"]):
            return {**base, "decision": "repeat", "reason": "recovered_after_previous_concern"}
        return {**base, "decision": "hold", "reason": "recovery_or_symptom_concern",
                "concern_type":"symptoms" if fb.get("limiter") in ("illness","pain") else "fatigue"}
    if fb.get("limiter") in ("time", "equipment"):
        return {**base, "decision": "repeat", "reason": "non_capacity_interruption"}
    if fb.get("difficulty") == "too_hard" or fb.get("limiter") == "fatigue":
        if target.get("prescription"):
            return {**base, "decision":"repeat", "reason":"completed_dose_difficult_recheck_before_progression"}
        if target["progression_level"] > 0:
            target["progression_level"] -= 1
        elif target["dose"] == "standard":
            target.update(dose="entry", progression_level=0)
        else:
            return {**base, "decision": "repeat" if (currently_recovered or fb.get("recovery") == "recovered") and age >= 2 else "hold",
                    "reason": "recovered_after_difficult_entry" if (currently_recovered or fb.get("recovery") == "recovered") and age >= 2 else "entry_dose_not_tolerated"}
        return {**base, "decision": "regress", "reason": "reported_dose_not_tolerated"}
    # A changed FTP is a changed absolute dose, not an earned progression.
    prescribed_ftp = latest.get("ftp_w")
    if p.get("dose") != "recorded" and prescribed_ftp is not None and ftp != prescribed_ftp:
        return {**base, "decision": "hold", "reason": "ftp_basis_changed"}
    if age > 21:
        return {**base, "decision":"repeat", "reason":"maintained_training_revalidate_dose"}
    comparable = []
    for r in reversed(completed):
        if (r["kind"] != latest["kind"] or r["prescription"].get("dose") != p.get("dose")
                or r["prescription"].get("progression_level", 0) != p.get("progression_level", 0)
                or p.get("dose") != "recorded" and r.get("ftp_w") != prescribed_ftp
                or p.get("dose") == "recorded" and course_history.dose_signature(r["prescription"]) != course_history.dose_signature(p)
                or (_day(as_of)-_day(r["actual"]["date"])).days > 28):
            break
        comparable.insert(0, r)
    successful, successful_dates = [], []
    for r in reversed(comparable):
        f = r["feedback"]
        execution = r.get("interval_execution", {}).get("status")
        work_ok = (execution == "on_target" or (execution == "ungraded" and f.get("work_completed") == "all")) and f.get("work_completed") not in ("partial", "none")
        # Duration-only and whole-ride NP cannot establish completion.
        work_end = sum(s["duration_minutes"] for s in r["prescription"]["steps"])
        if r["kind"] in QUALITY:
            cursor = 0
            for s in r["prescription"]["steps"]:
                cursor += s["duration_minutes"]
                if s["label"] == "effort":
                    work_end = cursor
        recovered = f.get("recovery") == "recovered" and f.get("recovery_date") is not None and 1 <= (_day(f["recovery_date"])-_day(r["actual"]["date"])).days <= 3
        if not (work_ok and r["actual"]["duration_minutes"] >= work_end+f.get("workout_start_s", 0)/60
                and f.get("difficulty") in ("easy", "about_right")
                and isinstance(f.get("rpe"), (int, float)) and f["rpe"] <= 8
                and f.get("limiter", "none") == "none" and recovered):
            break
        if not successful_dates or (_day(successful_dates[-1])-_day(r["actual"]["date"])).days >= 2:
            successful.append(r["session_id"])
            successful_dates.append(r["actual"]["date"])
    missing = [k for k in ("work_completed", "difficulty", "rpe", "recovery") if k not in fb]
    if latest.get("interval_execution", {}).get("status") == "on_target" and "work_completed" in missing:
        missing.remove("work_completed")
    base["questions"] = missing
    if len(successful) >= 2:
        target["progression_level"] += 1
        if target.get("prescription"):
            dose = target["prescription"]
            for step in dose["steps"]:
                if step["label"] == "effort":
                    step["duration_minutes"] += 1 if dose["kind"] == "quality" else 2
            dose["duration_minutes"] = sum(s["duration_minutes"] for s in dose["steps"])
            dose["progression_level"] = target["progression_level"]
        return {**base, "decision": "progress", "reason": "two_comparable_tolerated_exposures",
                "supporting_sessions": successful[:2], "evidence_basis": "Confirmed measured rides plus athlete-reported response; no FTP or adaptation inference."}
    return {**base, "decision": "repeat",
            "reason": "feedback_incomplete" if missing else "consolidate_current_dose",
            "successful_comparable_exposures": len(successful),
            "evidence_basis": "Two exposures, RPE <=8 and next 1–3 day recovery are product heuristics, not validated progression thresholds."}


def training_response(store, analysis, as_of):
    """Carry verified recent execution across blocks; plans and unpaired rides earn no credit."""
    activities = _eligible(store, as_of)
    streams = {s["id"]:s for s in store.records("activity_stream")}
    from .feedback import latest
    ride_feedback = latest(store, as_of)
    since = (_day(as_of)-timedelta(days=89)).isoformat()
    recent_start = (_day(as_of)-timedelta(days=27)).isoformat()
    reports,used = [],set()
    sessions = [s for block in store.coach_blocks() for s in _all_sessions(block)
                if s["status"] in ("completed","substituted","skipped") and s.get("reported_as_of","") <= as_of]
    for session in reversed(sessions):
        report = _evaluate(session,activities,streams,as_of,set())
        actual = report.get("actual") or {}
        stamp = actual.get("date") or session["prescription"]["date"]
        if not since <= stamp <= as_of:
            continue
        if session.get("activity_id"):
            if session["activity_id"] in used: continue
            used.add(session["activity_id"])
        report["ftp_w"]=session["ftp_w"]
        reports.append(report)
    external = analysis.get("course_execution")
    if not external or external.get("window", {}).get("start", as_of) > since:
        external = course_history.build(store, as_of, analysis.get("ftp_w"), days=90)
    for row in external["sessions"]:
        if "prescription" not in row:
            continue
        stamp = (row.get("actual") or {}).get("date") or row["date"]
        if not since <= stamp <= as_of:
            continue
        report = deepcopy(row)
        same = next((r for r in reports if r.get("activity_id") and r["activity_id"]==row.get("activity_id")),None)
        if same:
            if (same["status"]!="substituted" and row["status"]=="completed"
                    and same.get("interval_execution",{}).get("status")!="on_target"):

                report["feedback"] = {**row["feedback"], **same["feedback"]}
                reports.remove(same)
            else:
                continue
        reports.append(report)
    for r in reports:
        direct = ride_feedback.get(r.get("activity_id"))
        if direct and direct["reported_as_of"] >= (r.get("reported_as_of") or ""):
            r["feedback"] = {**r["feedback"], **direct["feedback"]}
            if direct["outcome"] in ("substituted","attempted"):
                r["status"] = direct["outcome"]
            elif r["feedback"].get("work_completed") in ("partial","none"):
                r["status"] = "attempted"
    for ident, row in ride_feedback.items():
        if ident not in activities or any(r.get("activity_id")==ident for r in reports):
            continue
        a = activities[ident]
        if recent_start <= a["date"] <= as_of:
            reports.append({"session_id":"ride:"+ident, "activity_id":ident, "kind":"free_ride",
                            "date":a["date"], "actual":{"date":a["date"]}, "feedback":row["feedback"],
                            "reported_as_of":row["reported_as_of"],
                            "status":"substituted" if row["outcome"]=="substituted" else "observed"})
    # Long-term dose memory and current feedback use different time horizons.
    reports = [r for r in reports if ((r.get("actual") or {}).get("date") or r["date"]) >= recent_start
               or (r["status"]=="completed" and r.get("actual") and r.get("kind") in QUALITY
                   and r.get("interval_execution",{}).get("status")=="on_target")]
    result=progression(reports,as_of,analysis.get("ftp_w"),analysis.get("subjective_recovery"),activities)
    result["memory_window"] = {"start":since, "end":as_of}
    if result["decision"] == "progress":
        later = [r for r in reports if (r.get("actual") or {}).get("date",r["date"]) >= result["reference_date"]
                 and r["status"] in ("attempted","substituted") and r["feedback"].get("limiter") not in ("time","equipment")]
        if later:
            result.update(decision="repeat", reason="recheck_after_recent_attempt", target=deepcopy(result["current_target"]))
    recent = [r for r in reports if r.get("feedback") and r["status"] in ("attempted","substituted","skipped","completed","observed")
              and ((r.get("actual") or {}).get("date") or r["date"]) >= recent_start]
    latest_feedback = max(recent,key=lambda r:(r.get("actual") or {}).get("date") or r["date"],default=None)
    if latest_feedback and result.get("current_target") and result["decision"] in ("repeat","progress"):
        latest_date=(latest_feedback.get("actual") or {}).get("date") or latest_feedback["date"]
        supporting=[r for r in reports if r["session_id"] in result["supporting_sessions"]]
        basis_date=max(((r.get("actual") or {}).get("date",r["date"]) for r in supporting),default="")
        if latest_date >= basis_date and (FAMILIES.get(latest_feedback["kind"])==result["current_target"]["protocol"] or latest_feedback["status"]=="substituted") and latest_feedback["feedback"].get("difficulty")=="too_hard":
            result.update(decision="repeat",reason="recent_execution_difficulty_preserve_completed_dose",
                          target=deepcopy(result["current_target"]),questions=[])
    if result["decision"] == "progress" and (analysis.get("recovery_assessment") or {}).get("allow_progression") is False:
        result.update(decision="repeat", reason="recheck_progression_after_recovery", target=deepcopy(result["current_target"]))
    result["source"]="local_and_icu_course_history"
    def verified(r):
        status = r.get("interval_execution",{}).get("status", "ungraded")
        work = r["feedback"].get("work_completed")
        return (r["status"]=="completed" and r.get("actual") and work not in ("partial","none")
                and (status=="on_target" or status=="ungraded" and work=="all"))
    result["verified_prescriptions"]=[{"session_id":r["session_id"],"date":r["actual"]["date"],"prescription":r["prescription"],
        "interval_execution":r.get("interval_execution")} for r in reports if verified(r) and r.get("kind") in QUALITY]
    result["confirmed_quality_sessions"]=len(result["verified_prescriptions"])
    result["recent_execution_feedback"]=latest_feedback
    return result


def review(store, analysis, as_of):
    _day(as_of)
    block = store.active_coach()
    if not block:
        return {"status": "no_active_block", "training_objective": analysis.get("training_objective"),
                "icu_calendar": analysis.get("icu_calendar"),
                "coach_guidance": analysis.get("coach_guidance"),
                "course_execution": analysis.get("course_execution"),
                "training_response": analysis.get("training_response"),
                "next_step": "复盘已读取的 ICU 课程；本地未激活训练周期，不表示 ICU 没有计划。" if (analysis.get("icu_calendar") or {}).get("workouts")
                             else "propose_plan, then start_coaching after the athlete chooses the plan.",
                "external_write_enabled": False}
    if as_of < block["last_change"]["as_of"]:
        raise ValueError("review date predates the latest coaching change")
    activities = _eligible(store, as_of)
    streams = {s["id"]: s for s in store.records("activity_stream")}
    reserved = {s["activity_id"] for s in _all_sessions(block) if s["activity_id"]}
    reports = []
    for session in _all_sessions(block):
        report = _evaluate(session, activities, streams, as_of, reserved)
        report["ftp_w"] = session["ftp_w"]
        reports.append(report)
    decision = analysis.get("training_response") or training_response(store, analysis, as_of)
    week = block["weeks"][-1]
    observed = [a for a in activities.values() if week["start"] <= a["date"] <= min(as_of, week["end"])]
    unplanned = [{"id": a["id"], "date": a["date"], "duration_minutes": a["duration_s"]/60}
                 for a in observed if a["id"] not in reserved]
    completed = [r for r in reports if r["status"] == "completed" and r["actual"]
                 and week["start"] <= r["actual"]["date"] <= week["end"]]
    pending = [r for r in reports if (r["status"] == "planned" and r["date"] > as_of) or r["status"] == "due_today"]
    questions = []
    for r in reports:
        if r["status"] in ("unconfirmed", "match_pending", "ambiguous", "needs_verification"):
            questions.append({"session_id": r["session_id"], "ask": "确认是哪次骑行，还是因时间、设备、疲劳等原因未骑；不能据缺记录判定失败。"})
    for field in decision["questions"]:
        questions.append({"session_id": decision["supporting_sessions"][-1], "field": field,
                          "ask": {"work_completed": "目标间歇是否全部完成？", "rpe": "整节课 RPE 0–10？",
                                  "difficulty": "难度偏轻、合适还是太难？", "recovery": "训练后次日或之后的恢复感受及日期？"}[field]})
    next_session = min(pending, key=lambda r: r["date"], default=None)
    if next_session:
        next_session = deepcopy(next_session)
        recovery = assess_recovery(analysis, _day(as_of))
        next_session["today_advice"] = recovery["session_action"] if next_session["date"] == as_of else "recheck_on_session_day"
    return {"status": "block_end_review" if as_of >= block["end"] else "active",
            "block": {k: block[k] for k in ("id", "revision", "start", "end", "goal_at_start")},
            "current_week": {"number": week["number"], "start": week["start"], "end": week["end"],
                             "planned_minutes": (sum(s["prescription"]["duration_minutes"] for s in week["sessions"])
                                + sum(w["duration_minutes"] for w in week.get("past_fixed", [])+week["plan"]["week_plan"] if w.get("fixed"))),
                             "observed_minutes": round(sum(a["duration_s"]/60 for a in observed), 2),
                             "confirmed_sessions": len(completed),
                             "unplanned_or_unmatched": unplanned,
                             "unknown_days_are_not_rest": True},
            "sessions": reports, "progression": decision, "next_session": next_session,
            "training_objective": analysis.get("training_objective"),
            "icu_calendar": analysis.get("icu_calendar"),
                "coach_guidance": analysis.get("coach_guidance"),
            "questions": questions, "current_recovery": {
                "data_date": analysis.get("as_of"), "data_age_days": analysis.get("data_age_days", 0),
                "caution_flags": analysis.get("caution_flags", []),
                "subjective": analysis.get("subjective_recovery"),
                "decision": assess_recovery(analysis, _day(as_of))},
            "next_step": "update_coaching previews a revision; apply=true persists only the local plan.",
            "limitations": ["A confirmed ride is not automatic interval compliance.",
                            "Unpaired historical rides support initial placement only.",
                            "No optimal periodisation or automatic FTP increase is claimed.",
                            "A block is a rolling coaching horizon; only its current week is prescribed."],
            "external_write_enabled": False}


def checkin(store, as_of, recovery, limiter="none", notes=""):
    _day(as_of)
    if recovery not in ("recovered", "normal_tired", "not_recovered"):
        raise ValueError("invalid recovery")
    if limiter not in ("none", "fatigue", "illness", "pain"):
        raise ValueError("invalid current recovery limiter")
    if not isinstance(notes, str) or len(notes) > 1000:
        raise ValueError("notes must be at most 1000 characters")
    record = {"date": as_of, "recovery": recovery, "limiter": limiter, "notes": notes,
              "source": "athlete_report"}
    store.put_many("coach_checkin", [record])
    return {"stored": 1, "checkin": record, "external_write_enabled": False}


def subjective_history(store, as_of):
    start = (_day(as_of)-timedelta(days=6)).isoformat()
    entries = [r for r in store.records("coach_checkin") if start <= r["date"] <= as_of]
    from .feedback import latest
    for kind in ("course_feedback", "ride_feedback"):
        for row in latest(store, as_of, kind).values():
            fb = row["feedback"]
            stamp = fb.get("recovery_date")
            if stamp and start <= stamp <= as_of:
                entries.append({"activity_id":row["activity_id"], "date":stamp, "recovery":fb["recovery"],
                                "source":kind, "training_limiter":fb.get("limiter")})
    # Closed blocks still contain dated recovery reports relevant to a new block.
    import json
    for payload, in store.db.execute("SELECT payload FROM coach_blocks"):
        for session in _all_sessions(json.loads(payload)):
            fb = session["feedback"]
            stamp = fb.get("recovery_date")
            if session.get("reported_as_of") and session["reported_as_of"] > as_of:
                continue
            if stamp and start <= stamp <= as_of:
                entries.append({"session_id": session["id"], "date": stamp, "recovery": fb["recovery"],
                                "source":"post_session_report", "training_limiter":fb.get("limiter")})
    days = []
    for stamp in sorted({e["date"] for e in entries}):
        reports = [e for e in entries if e["date"] == stamp]
        concern = any(e["recovery"] == "not_recovered" or e.get("limiter") in ("fatigue","illness","pain") for e in reports)
        days.append({"date":stamp, "status":"caution" if concern else "reported_recovered"
                     if all(e["recovery"] == "recovered" for e in reports) else "normal_tired",
                     "source":"athlete_report", "reports":reports})
    return days


def subjective_context(store, as_of):
    return next((r for r in subjective_history(store, as_of) if r["date"] == as_of), None)


def update(store, analysis, as_of, goal, apply=False):
    if type(apply) is not bool:
        raise ValueError("apply must be boolean")
    calendar = analysis.get("icu_calendar") or {}
    if calendar_plan.incomplete(calendar) or (calendar.get("workouts")
            and analysis.get("data_review",{}).get("recommendation_permission")=="needs_data"):
        return icu_calendar.existing_plan_result(analysis)
    report = review(store, analysis, as_of)
    if report["status"] == "no_active_block":
        if calendar.get("workouts"):
            plan = recommend(analysis, analysis.get("ftp_w"), as_of, goal=goal)
            plan.update(icu_calendar=calendar, ftp_basis=analysis["ftp_basis"], data_review=analysis["data_review"])
            return {**report, "status":"preview", "applied":False, "saved":False, "plan":plan,
                    "next_step":"propose_plan to save the combined local draft."}
        return report
    block = store.active_coach()
    old = deepcopy(block)
    if as_of >= block["end"]:
        return {**report, "next_step": "End the block, review its outcomes and start a fresh proposal; no automatic extension.", "applied": False}
    current = block["weeks"][-1]
    continuing = as_of < current["end"]
    decision = report["progression"]
    target = decision["target"]
    # Keep the chosen family until reviewed; auto history proxies cannot silently change it.
    protocol = (target or {}).get("protocol") or current["plan"]["protocol_basis"]["requested_protocol"]
    if goal and goal.get("preferred_protocol") is not None:
        protocol = goal["preferred_protocol"]
    context = dict(decision)
    if continuing:
        protected = [s for s in current["sessions"] if s["prescription"]["date"] <= as_of or s["status"] != "planned"]
        activities = _eligible(store, as_of)
        observed = [a for a in activities.values() if current["start"] <= a["date"] <= as_of]
        # Count imported unpaired/self-reported rides for the remaining time budget as well.
        recalled = [a for a in store.records("activity") if current["start"] <= a["date"] <= as_of
                    and a["id"] not in activities and a.get("value_provenance") == "self_reported"
                    and a.get("source_status") == "independent" and a.get("indoor") is True and a.get("duration_s")]
        spent = sum(a["duration_s"]/60 for a in observed+recalled)
        limits = current["budget"]
        adjustment = limits.get("recovery_adjustment", {})
        original_cap = adjustment.get("unadjusted_weekly_minutes_cap", limits["weekly_minutes_cap"])
        original_tss = adjustment.get("unadjusted_weekly_tss_proxy_cap", limits.get("weekly_tss_proxy_cap"))
        # Protect consumed or elapsed slots; unknown past work is not made up later.
        actual_ids = {a["id"] for a in observed+recalled}
        actual_dates = {a["date"] for a in observed+recalled}
        reserved = [s for s in protected if s["activity_id"] not in actual_ids
                    and s["prescription"]["date"] not in actual_dates]
        reserved_minutes = sum(s["prescription"]["duration_minutes"] for s in reserved)
        reserved_tss = _tss_range([s["prescription"] for s in reserved])[1]
        # Fixed ICU appointments never become local sessions. Carry their elapsed
        # slots across revisions, charging actuals in preference to a reservation.
        past_fixed = current.get("past_fixed", []) + [
            w for w in current["plan"]["week_plan"] if w.get("fixed") and w["date"] <= as_of]
        elapsed = [e for w in past_fixed if w["date"] not in actual_dates
                   for e in w["events"] if e["cycling"]]
        reserved_minutes += sum(e["duration_minutes"] or 0 for e in elapsed)
        reserved_tss += sum((e["load_range"] or [0,0])[1] for e in elapsed)
        known_tss = [a["duration_s"]/3600*(a["normalized_power_w"]/analysis["ftp_w"])**2*100
                     for a in observed if a.get("normalized_power_w") is not None and analysis.get("ftp_w")]
        known_complete = len(known_tss) == len(observed) and not recalled
        # Re-evaluate from the original cap, never multiply an already reduced draft.
        remaining_tss = max(0, original_tss-sum(known_tss)-reserved_tss) if original_tss is not None and known_complete else None
        context.update(spent_minutes=spent, spent_tss=sum(known_tss) if known_complete else None,
                       reserved_minutes=reserved_minutes, reserved_tss=reserved_tss,
                       window_end=current["end"], blocked_dates=[s["prescription"]["date"] for s in protected],
                       remaining_minutes=max(0, original_cap-spent-reserved_minutes),
                       remaining_sessions=max(0, (goal or {}).get("weekly_sessions", 3)-len(observed+recalled)-len(reserved)-len(elapsed)),
                       remaining_tss=remaining_tss,
                       allow_quality=not any(e["kind"]=="quality" for w in past_fixed for e in w["events"])
                       and not any(s["prescription"]["kind"] in QUALITY for s in protected)
                       and not any(r["kind"] in QUALITY for r in report["sessions"]
                                   if r["status"] == "completed" and r["actual"] and current["start"] <= r["actual"]["date"] <= current["end"]),
                       budget_evidence={"observed_minutes": spent, "reserved_past_or_skipped_minutes": reserved_minutes,
                                        "unadjusted_weekly_minutes_cap": original_cap,
                                        "unperformed_past_sessions_not_carried_forward": True,
                                        "unknown_actual_tss": not known_complete})
    else:
        protected = []
        context["window_end"] = min(block["end"], (_day(as_of)+timedelta(days=7)).isoformat())
    plan = recommend(analysis, analysis.get("ftp_w"), as_of, goal=goal, protocol=protocol, coaching=context)
    plan["icu_calendar"] = analysis.get("icu_calendar")
    plan["ftp_basis"] = analysis["ftp_basis"]
    plan["data_review"] = analysis["data_review"]
    n = current["number"] if continuing else current["number"]+1
    sessions = _sessions(block["id"], n, plan)
    protected_dates = {s["prescription"]["date"] for s in protected}
    if protected_dates & {s["prescription"]["date"] for s in sessions}:
        raise ValueError("revision would overwrite a protected session")
    if continuing:
        current["sessions"] = sorted(protected+sessions, key=lambda s: s["prescription"]["date"])
        current["past_fixed"] = past_fixed
        current["plan"] = plan
    else:
        block["weeks"].append({"number": n, "start": plan["week_plan"][0]["date"],
                               "end": context["window_end"], "plan": plan, "budget": deepcopy(plan["planning_limits"]), "sessions": sessions})
    changed = old["weeks"] != block["weeks"]
    changes = {"as_of": as_of, "reason": "replan_remaining_week" if continuing else "next_week",
               "decision": decision, "budget": context.get("budget_evidence"),
               "protected_session_ids": [s["id"] for s in protected]}
    block["last_change"] = changes
    if apply and changed:
        proposal = store.proposal(plan)
        block["weeks"][-1]["proposal_id"] = proposal["id"]
        store.save_coach(block)
    return {"status": "revised" if apply and changed else "preview" if changed else "unchanged",
            "applied": bool(apply and changed), "block_id": block["id"], "revision": block["revision"],
            "proposal_id": block["weeks"][-1].get("proposal_id") if apply or not changed else None,
            "changes": changes, "plan": plan,
            "next_step": "Continue with coach_review and record_training. After apply, proposal_id can be used with preview_icu for the remaining plan; remote write still requires the separate writer.",
            "external_write_enabled": False}


def end(store, as_of, reason):
    _day(as_of)
    if not isinstance(reason, str) or not 1 <= len(reason) <= 1000:
        raise ValueError("a block review reason is required")
    block = store.active_coach()
    if not block:
        raise ValueError("no active coaching block")
    if as_of < block["last_change"]["as_of"]:
        raise ValueError("as_of predates the latest coaching change")
    block["status"] = "completed" if as_of >= block["end"] else "ended"
    block["last_change"] = {"as_of": as_of, "reason": reason}
    store.save_coach(block)
    return {"block_id": block["id"], "status": block["status"], "revision": block["revision"],
            "external_write_enabled": False}


def human(result):
    if "progression" not in result:
        from .projection import _human_objective
        lines = coach_guidance.human(result.get("coach_guidance"))
        lines.extend(_human_objective(result.get("training_objective")))
        if not result.get("coach_guidance"):
            lines.extend(icu_calendar.human(result.get("icu_calendar")))
            lines.append(result.get("next_step", str(result)))
        return {"format": "markdown", "text": "\n".join(lines)}
    block, week, decision = result["block"], result["current_week"], result["progression"]
    lines = coach_guidance.human(result.get("coach_guidance")) + [f"训练周期：{block['start']} 至 {block['end']}，第 {week['number']} 周。",
             f"计划周（{week['start']} 至 {week['end']}）已记录 {week['observed_minutes']:g} 分钟，已确认配对 {week['confirmed_sessions']} 节。",
             f"下一次同类质量课：{DECISIONS[decision['decision']]}。"]
    from .projection import _human_objective
    lines.extend(_human_objective(result.get("training_objective")))
    if not result.get("coach_guidance"):
        lines.extend(icu_calendar.human(result.get("icu_calendar")))
    nxt = result["next_session"]
    if nxt:
        p = nxt["prescription"]
        work = [s for s in p["steps"] if s["label"] == "effort"]
        detail = "；".join(f"{s['duration_minutes']} 分钟 @ {s['power_w'][0]}–{s['power_w'][1]} W" for s in work if s.get("power_w"))
        lines.append(f"下一节 {p['date']}：{LABELS[p['kind']]} {p['duration_minutes']} 分钟。" + detail)
        lines.append("当天复核恢复感受和可用健康记录；热身异常吃力、身体不适时调整为轻松骑或休息。")
        if nxt.get("today_advice") in ("easy_or_rest", "rest_and_review"):
            lines.append("今日多项恢复信号、持续异常或不适反馈需要处理：先轻松骑或休息，再复核后续质量课。")
        elif nxt.get("today_advice") == "check_warmup":
            lines.append("目前是孤立波动：先核对体感与热身反应，保持熟悉剂量，不据此削减整周。")
    for question in result["questions"]:
        lines.append("- "+question["ask"])
    if decision.get("next_step"):
        lines.append("此前因疲劳或不适取消训练，先记录当前恢复感受，再决定是否恢复质量课。")
    if not decision["supporting_sessions"]:
        lines.append("先完成当前剂量，记录反馈后决定下一次进阶。")
    return {"format": "markdown", "text": "\n".join(lines)}
