"""ICU course/actual execution history and athlete feedback, separate from raw records."""
from copy import deepcopy
from datetime import date, timedelta
from . import icu_calendar
from .execution import interval_execution
from .metrics import _num
from .store import valid_date, number
from .training import exclusion

VERSION = "course-history-1"
FEEDBACK_FIELDS = {"rpe", "work_completed", "difficulty", "limiter", "recovery",
                   "recovery_date", "notes", "workout_start_s", "pre_ride_meal",
                   "during_carbs_g", "during_fluids_ml", "sports_drink", "hunger", "thirst",
                   "leg_fatigue", "heat", "gi_discomfort"}


def eligible(store, as_of):
    rows = store.records("activity")
    _, rejected = store.icu_sync_scope(min((r["date"] for r in rows), default=as_of), as_of)
    return {r["id"]: r for r in rows if r["date"] <= as_of and exclusion(r, rejected) is None
            and (_num(r.get("duration_s")) or 0) > 0}


def activity_report(activity):
    """Prefer an explicit local report when merging with remote activity fields."""
    return {k:activity[field] for k,field in (("rpe","icu_rpe"),("during_carbs_g","carbs_ingested"))
            if activity and activity.get(field) is not None}


def validate_feedback(fb, activity, as_of):
    if not isinstance(fb, dict) or set(fb)-FEEDBACK_FIELDS:
        raise ValueError("unsupported feedback fields")
    for key in ("sports_drink","hunger","thirst","leg_fatigue","heat","gi_discomfort"):
        if key in fb and type(fb[key]) is not bool:
            raise ValueError("invalid feedback "+key)
    for key, limit in (("during_carbs_g",2000),("during_fluids_ml",20000)):
        if key in fb:
            number(fb[key],0,limit,key)
    enums = {"pre_ride_meal": ("fasted","missed_meal","fed"),
             "work_completed": ("all", "partial", "none", "unknown"),
             "difficulty": ("easy", "about_right", "too_hard"),
             "limiter": ("none", "time", "equipment", "fatigue", "illness", "pain", "other"),
             "recovery": ("recovered", "normal_tired", "not_recovered")}
    for key, choices in enums.items():
        if key in fb and fb[key] not in choices:
            raise ValueError("invalid feedback "+key)
    if "rpe" in fb:
        number(fb["rpe"], 0, 10, "rpe")
    if "workout_start_s" in fb:
        number(fb["workout_start_s"], 0, 86400, "workout_start_s")
    if "notes" in fb and (not isinstance(fb["notes"], str) or len(fb["notes"]) > 1000):
        raise ValueError("notes must be text up to 1000 characters")
    if ("recovery" in fb) != ("recovery_date" in fb):
        raise ValueError("recovery requires recovery_date")
    if "recovery_date" in fb and (not activity or not activity["date"] < valid_date(fb["recovery_date"]) <= as_of):
        raise ValueError("recovery_date must follow the actual ride and be on or before as_of")


def prescription(course, ftp):
    """Expand repetitions in execution order and retain prescribed absolute watts."""
    basis = _num((course.get("workout_doc") or {}).get("ftp")) or ftp
    steps = []
    def walk(rows):
        for row in rows:
            reps = row.get("reps", 1)
            if type(reps) is not int or not 1 <= reps <= 100:
                raise ValueError("unsupported repetition count")
            for _ in range(reps):
                if row.get("steps"):
                    walk(row["steps"])
                    continue
                seconds = _num(row.get("duration"))
                if not seconds or row.get("until_lap_press") or row.get("freeride") or row.get("maxeffort"):
                    raise ValueError("unsupported course timing or target")
                raw = row.get("power") or {}
                units = str(raw.get("units") or "").lower()
                target = raw if units in ("w", "watts") else row.get("_power") or {}
                lo, hi = _num(target.get("start")), _num(target.get("end"))
                if lo is None or hi is None:
                    lo = hi = _num(target.get("value"))
                if lo is None and units == "%ftp" and basis:
                    lo, hi = _num(raw.get("start")), _num(raw.get("end"))
                    if lo is None or hi is None:
                        lo = hi = _num(raw.get("value"))
                    if lo is not None:
                        lo, hi = lo*basis/100, hi*basis/100
                if lo is None or hi is None or lo < 0 or hi < 0:
                    raise ValueError("prescribed absolute watts unavailable")
                lo, hi = min(lo, hi), max(lo, hi)
                intensity = row.get("intensity")
                label = ("warmup" if row.get("warmup") or intensity == "warmup" else
                         "cooldown" if row.get("cooldown") or intensity == "cooldown" else
                         "recovery" if intensity == "recovery" else
                         "effort" if intensity == "interval" or basis and lo >= .8*basis else "steady")
                steps.append({"label": label, "duration_minutes": seconds/60,
                              "power_w": [lo, hi], "ftp_fraction": [lo/basis, hi/basis] if basis else None})
    walk((course.get("workout_doc") or {}).get("steps") or [])
    efforts = [s for s in steps if s["label"] == "effort"]
    if not efforts or not basis:
        return None
    kind = ("tempo" if max(s["power_w"][1] for s in efforts) < .95*basis else
            "quality" if max(s["duration_minutes"] for s in efforts) <= 5 else "threshold")
    return {"date": course["date"], "kind": kind, "duration_minutes": sum(s["duration_minutes"] for s in steps),
            "steps": steps, "dose": "recorded", "progression_level": 0,
            "source_event_id": course["event_id"], "ftp_w": basis,
            "purpose": "Repeat the recorded course's absolute work dose."}


def grade(p, activity, stream, feedback):
    if not stream or stream.get("sampling") != "native":
        return {"status": "ungraded", "reason": "native_power_stream_missing", "blocks": []}
    if stream.get("date") != activity["date"]:
        return {"status":"ungraded","reason":"stream_activity_date_mismatch","blocks":[]}
    graded = deepcopy(p)
    for step in graded["steps"]:
        lo, hi = step["power_w"]
        # Fixed targets have ordinary trainer fluctuations; expose this tolerance.
        tolerance = max(10., .05*max(lo, hi))
        step["power_w"] = [max(0, lo-tolerance), hi+tolerance]
    session = {"prescription": graded, "feedback": feedback}
    explicit = feedback.get("workout_start_s")
    assessed = interval_execution(session, activity, stream, anchor_s=0 if explicit is None else explicit,
                                  include_support=True)
    blocks = assessed.get("blocks", [])
    effort_indices = [i for i, s in enumerate(p["steps"]) if s["label"] == "effort"]
    if not blocks or len(blocks) != len(p["steps"]):
        return assessed
    if explicit is None:
        # No offset search: accept the recording start only when its warmup and
        # every separating recovery reproduce the paired course's structure.
        times = stream["streams"].get("time", [])
        supports = [b for i,b in enumerate(blocks) if i < effort_indices[-1] and b["label"] != "effort"]
        if not times or times[0] != 0 or not supports or any(
                b["coverage"] < .9 or b["mean_power_w"] is None
                or not b["target_w"][0] <= b["mean_power_w"] <= b["target_w"][1] for b in supports):
            return {"status": "ungraded", "reason": "course_start_alignment_unverified", "blocks": [],
                    "next_step": "Confirm workout_start_s if the recording includes extra warmup."}
        alignment = "recording_start_verified_by_warmup_and_recoveries"
    else:
        alignment = "athlete_confirmed_elapsed_start"
    efforts = []
    for i in effort_indices:
        block = dict(blocks[i])
        block["evaluation_band_w"] = block["target_w"]
        block["target_w"] = p["steps"][i]["power_w"]
        block["power_control_status"] = block["status"]
        lo,hi = block["evaluation_band_w"]
        block["completion_verified"] = (block["coverage"] >= .9
            and block["at_or_above_lower_fraction"] is not None and block["at_or_above_lower_fraction"] >= .8
            and block["mean_power_w"] is not None and lo <= block["mean_power_w"] <= hi)
        block["status"] = ("unknown" if block["coverage"] < .9 else
                           "on_target" if block["completion_verified"] else "off_target")
        efforts.append(block)
    status = ("ungraded" if any(b["status"] == "unknown" for b in efforts) else
              "on_target" if all(b["status"] == "on_target" for b in efforts) else "off_target")
    return {"status": status, "blocks": efforts, "alignment": alignment,
            "work_minutes": sum(p["steps"][i]["duration_minutes"] for i in effort_indices),
            "heuristics": "Native elapsed time; >=90% coverage, >=80% covered seconds at/above lower bound, mean in target band expanded by max(10 W,5%). In-band occupancy separately describes power control; short overshoots do not erase completion. Warmup/recovery means within tolerance with >=90% coverage verify zero anchor; no offset fitting. This measures execution, not RPE or recovery."}


def record(store, event_id, as_of, outcome, activity_id=None, feedback=None):
    valid_date(as_of)
    if type(event_id) is not int or event_id <= 0 or outcome not in ("completed", "substituted", "skipped"):
        raise ValueError("valid event_id and completed/substituted/skipped outcome required")
    cached = icu_calendar._record(store) or {}
    available_courses = {r["event_id"]:r for r in cached.get("history_workouts",[])}
    available_courses.update({r["event_id"]:r for r in (cached.get("snapshot") or {}).get("workouts",[])})
    from .feedback import latest
    course = available_courses.get(event_id) or latest(store, as_of, "course_feedback").get(event_id,{}).get("course")
    if not course or course["date"] > as_of:
        raise ValueError("past or today's cached ICU course required")
    previous = max((r for r in store.records("course_feedback") if r.get("scope")==icu_calendar._scope()
                    and r["event_id"]==event_id and r["reported_as_of"]<=as_of),
                   key=lambda r:r["reported_as_of"],default={})
    if outcome == "skipped" and activity_id:
        raise ValueError("skipped course cannot bind an activity")
    if outcome != "skipped" and not activity_id:
        activity_id = (previous.get("activity_id") if previous.get("outcome")==outcome else None) or course.get("paired_activity_id")
    actual = eligible(store, as_of).get(activity_id)
    if outcome != "skipped" and not actual:
        raise ValueError("eligible measured actual ride required")
    preserved = previous.get("feedback",{}) if previous.get("outcome")==outcome and previous.get("activity_id")==activity_id else {}
    feedback = {**preserved, **(feedback or {})}
    if outcome == "completed":
        feedback.setdefault("work_completed", "all")
    validate_feedback(feedback, actual, as_of)
    item = {"id": f"{icu_calendar._scope()}:{event_id}:{as_of}", "scope": icu_calendar._scope(),
            "event_id": event_id, "reported_as_of": as_of, "outcome": outcome,
            "activity_id": activity_id, "feedback": feedback, "course": deepcopy(course)}
    store.put_many("course_feedback", [item])
    return {"recorded": True, "event_id": event_id, "outcome": outcome, "feedback": feedback,
            "activity_id": activity_id, "external_write_enabled": False}


def build(store, as_of, ftp, days=28):
    since = (date.fromisoformat(as_of)-timedelta(days=days-1)).isoformat()
    calendar = icu_calendar.read(store, since, as_of)
    cached = icu_calendar._record(store) or {}
    courses = {r["event_id"]: r for r in cached.get("history_workouts",[]) if since <= r["date"] <= as_of}
    courses.update({r["event_id"]:r for r in calendar["workouts"]})
    feedback = {}
    for row in sorted(store.records("course_feedback"), key=lambda r:r["reported_as_of"]):
        if row.get("scope") == icu_calendar._scope() and row["reported_as_of"] <= as_of and since <= row["course"]["date"] <= as_of:
            feedback[row["event_id"]] = row
            courses.setdefault(row["event_id"], row["course"])
    from .feedback import latest
    ride_reports = latest(store, as_of)
    activities = eligible(store, as_of)
    streams = {r["id"]:r for r in store.records("activity_stream")}
    health = {r["date"]:r for r in store.records("wellness") if r["date"] <= as_of}
    provenance = {r["date"]:r.get("selected_sources", {}) for r in store.wellness_provenance()}
    sessions, pending, used = [], [], set()
    for course in sorted(courses.values(), key=lambda r:(r["date"],r["event_id"])):
        if str(course.get("sport") or "").lower() not in ("ride","virtualride","cycling","indoorcycling","indoor cycling","virtual cycling"):
            continue
        try:
            p = prescription(course, ftp)
        except ValueError as exc:
            sessions.append({"event_id":course["event_id"],"date":course["date"],
                             "status":"unsupported_structure","reason":str(exc)})
            continue
        if p is None:
            continue
        reported = feedback.get(course["event_id"], {})
        fb = reported.get("feedback", {})
        aid = reported.get("activity_id") if reported else course.get("paired_activity_id")
        actual = activities.get(aid)
        fb = {**activity_report(actual), **fb}
        outcome = reported.get("outcome")
        direct = ride_reports.get(aid, {})
        if direct and direct["reported_as_of"] >= reported.get("reported_as_of",""):
            fb = {**fb, **direct["feedback"]}
            if direct["outcome"] in ("substituted","attempted"):
                outcome = direct["outcome"]
        execution = {"status":"ungraded","reason":"activity_not_linked_or_unavailable","blocks":[]}
        status = outcome if outcome in ("substituted","skipped") else "unconfirmed"
        if actual and outcome not in ("substituted","skipped"):
            execution = grade(p, actual, streams.get(aid), fb)
            if execution.get("reason") == "native_power_stream_missing":
                pending.append(aid)
            explicit_complete = outcome == "completed" and fb.get("work_completed") == "all"
            if (execution["status"] == "on_target" or explicit_complete and execution["status"] == "ungraded") and outcome != "attempted" and fb.get("work_completed") not in ("partial","none"):
                status = "completed"
            else:
                status = "attempted"
        if aid and aid in used:
            status = "duplicate_activity"
        if aid:
            used.add(aid)
        context = {}
        stamp = actual["date"] if actual else course["date"]
        for key,day in (("training_day",(date.fromisoformat(stamp)).isoformat()),
                        ("next_wake_day",(date.fromisoformat(stamp)+timedelta(days=1)).isoformat())):
            if day in health:
                context[key] = {"date":day, **{f:health[day].get(f) for f in ("sleep_hours","hrv_ms","resting_hr_bpm")},
                                "sources":provenance.get(day,{})}
        sessions.append({"session_id":f"icu:{course['event_id']}", "event_id":course["event_id"],
                         "name":course.get("name"), "date":course["date"], "kind":p["kind"],
                         "status":status, "reported_outcome":outcome, "source":"icu_course_execution", "prescription":p, "ftp_w":p["ftp_w"],
                         "activity_id":aid, "actual":{"date":actual["date"],"duration_minutes":actual["duration_s"]/60,
                             "normalized_power_w":actual.get("normalized_power_w")} if actual else None,
                         "interval_execution":execution, "feedback":fb, "reported_as_of":reported.get("reported_as_of"),
                         "completion_basis":"native_work_bouts" if status=="completed" and execution["status"]=="on_target"
                                            else "athlete_report" if status=="completed" else None,
                         "context":context})
    return {"version":VERSION,"window":{"start":since,"end":as_of},"calendar_status":calendar["status"],
            "sessions":sessions,"verified_quality_sessions":sum(r["status"]=="completed" for r in sessions),
            "pending_stream_ids":sorted(set(pending)),
            "temporal_scope":"training_day contains preceding-night/wake-day data; next_wake_day is subsequent recovery, never pre-ride readiness."}


def evidence_text(history):
    lines = []
    for row in history.get("sessions", []):
        if row["status"] == "completed":
            efforts = [s for s in row["prescription"]["steps"] if s["label"]=="effort"]
            minutes = [s["duration_minutes"] for s in efforts]
            dose = f"{len(efforts)}×{minutes[0]:g}" if len(set(minutes))==1 else "+".join(f"{m:g}" for m in minutes)
            power = efforts[0]["power_w"]
            watts = f"{power[0]:g}" if power[0]==power[1] else f"{power[0]:g}–{power[1]:g}"
            lines.append(f"{row['actual']['date']} 已完成 {dose} 分钟 @{watts} W。")
        elif row["status"] in ("substituted","skipped"):
            action = "改骑替代路线/课程" if row["status"]=="substituted" else "取消原课"
            difficulty = "，反馈原课难以坚持" if row["feedback"].get("difficulty")=="too_hard" else ""
            lines.append(f"{row['date']} {action}{difficulty}。")
    return lines


def dose_signature(p):
    return [(s["label"], s["duration_minutes"], s.get("power_w")) for s in p["steps"]]
