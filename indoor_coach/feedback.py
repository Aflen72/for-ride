"""Single entry point for dated reports. Activity notes never award compliance."""
from datetime import date, timedelta
from hashlib import sha256
import re

from . import course_history, icu_calendar
from .store import valid_date


def latest(store, as_of, kind="ride_feedback"):
    key = "activity_id" if kind == "ride_feedback" else "event_id"
    scope = icu_calendar._scope()
    rows = sorted(store.records(kind), key=lambda row: row["reported_as_of"])
    return {r[key]: r for r in rows if r["reported_as_of"] <= as_of and r.get("scope") == scope}


def _ride_context(text):
    """Retain explicit rider observations only. No estimated grams from bottles or foods."""
    fields = {}
    if re.search(r"明天|下次|打算|如果|建议|(?<!原)计划|假如|比如|[?？]",text):
        return {}
    parts = [s.strip() for s in re.split(r"[。！!，,；;\n]", text) if s.strip()]
    parts = [s for s in parts if not re.search(r"想[吃喝]|如果|明天|下次|打算|应该|可能|准备|建议|计划|假如|比如|是否|[?？]|估计|担心|好像|并非|不是|不确定|本来|每小时|每[0-9]+分|骑后|结束后|练完|骑完",s)]
    meal = {"fasted":r"空腹(?:骑|上车|训练)|(?:骑前|训练前|上车前)(?:是)?空腹",
            "missed_meal":r"(?:骑前|训练前|上车前)(?:没|没有)吃|(?:没|没有)吃(?:早饭|午饭|晚饭|早餐|午餐|晚餐)就(?:骑|上车|练)",
            "fed":r"(?:骑前|训练前|上车前)(?:已|有)?吃了"}
    states = {v for v,p in meal.items() for s in parts if re.search(r"(?<!没)(?<!不)(?:"+p+r")",s)}
    if len(states)==1:
        fields["pre_ride_meal"] = states.pop()
    parts = [s for s in parts if not re.search(r"不(?!舒服)|没有|(?<!腿)没|未|无|骑前|训练前|上车前|前一天",s)]
    for k,p in {"hunger":"很饿|饿了|饥饿|肚子饿", "thirst":"口渴|很渴", "leg_fatigue":"腿软|腿没劲|腿发沉|腿沉",
                "heat":"太热|过热|闷热", "gi_discomfort":"反胃|胃不舒服|胃胀|胃痛",
                "sports_drink":"喝了.{0,8}运动饮料"}.items():
        if any(re.search(p,s) for s in parts):
            fields[k] = True
    ride_parts = []
    during = False
    for s in parts:
        if re.search("骑中|训练中|全程|骑行中|路上|途中|组间",s):
            during = True
        if during:
            ride_parts.append(s)
    for key,pattern,limit in (
        ("during_carbs_g",r"(?:补(?:了|充了?)?|摄入(?:了)?|吃了)\s*(\d+(?:\.\d+)?)\s*(?:克|g)(?:碳水|糖)",2000),
        ("during_fluids_ml",r"(?:喝(?:了)?(?:水|了水)?|补水|饮水)\s*(\d+(?:\.\d+)?)\s*(?:毫升|ml)",20000)):
        values = [float(v) for s in ride_parts
                  for v in re.findall(pattern,s,re.I)]
        if len(values)==1 and values[0]<=limit:
            fields[key] = values[0]
    return fields


def parse(text):
    # Only literal reports. Unrecognised free text remains a note.
    fields = _ride_context(text)
    if text:
        fields["notes"] = text
    if re.search(r"如果|明天|下次|打算|(?<!原)计划|假如|比如|[?？]",text):
        return fields
    match = re.search(r"(?<![a-z])RPE\s*[:：=]?\s*(\d+(?:\.\d+)?)(?![\d.])", text, re.I)
    if match:
        fields["rpe"] = float(match[1])
    for key, patterns in [
        ("difficulty", {"too_hard": "无法完全坚持|没能坚持|太难了|难度太高|坚持不下去",
                        "about_right": "难度合适|难度刚好", "easy": "难度偏低|感觉太轻松"}),
        ("recovery", {"not_recovered": "今天还没恢复|今天未恢复|尚未恢复|今天没恢复",
                      "recovered": "今天恢复正常|今天已恢复|今天完全恢复|^已恢复$",
                      "normal_tired": "正常疲劳"}),
        ("work_completed", {"partial": "只完成了部分|工作段未全部完成", "all": "工作段全部完成|完成了全部工作段"}),
        ("limiter", {"equipment": "设备故障", "time": "时间不够", "illness": "今天生病了", "pain": "今天有疼痛"})]:
        matches = [value for value, pattern in patterns.items()
                   if re.search(r"(?<!不是)(?<!没有)(?<!并非)(?<!不)(?:"+pattern+r")", text)]
        if len(matches) == 1:
            fields[key] = matches[0]
    return fields


def record(store, as_of, text="", *, activity_id=None, event_id=None, session_id=None,
           ride_date=None, feedback=None, outcome=None):
    from . import coaching
    today = date.fromisoformat(valid_date(as_of))
    if not isinstance(text, str) or len(text) > 1000 or feedback is not None and not isinstance(feedback, dict):
        raise ValueError("invalid report")
    if event_id is not None and (type(event_id) is not int or event_id <= 0):
        raise ValueError("invalid event identifier")
    if event_id is not None and session_id is not None:
        raise ValueError("choose one course")
    if ride_date is None and not any((activity_id, event_id, session_id)) and "昨天" in text:
        ride_date = (today-timedelta(days=1)).isoformat()
    if ride_date is not None and valid_date(ride_date) > as_of:
        raise ValueError("future ride")
    fields = parse(text)
    fb = {**fields, **(feedback or {})}
    if not fb and not outcome:
        raise ValueError("report required")
    if outcome is None and re.search("改骑了|改骑|换成了|选择.{1,30}替代", text) and not re.search("没改骑|没有改骑|准备|打算|(?<!原)计划|明天|下次|如果|假如|[?？]", text):
        outcome = "substituted"
    if not any((activity_id, event_id, session_id, ride_date, outcome)) and set(fb) <= {"recovery", "limiter", "notes", "recovery_date"}:
        if fb.get("recovery") and fb.get("recovery_date", as_of) == as_of:
            return coaching.checkin(store, as_of, fb["recovery"], fb.get("limiter", "none"), fb.get("notes", ""))
        return {"recorded": False, "needs": "ride_date_or_activity_id_or_current_recovery"}
    if "recovery" in fields and "recovery" not in (feedback or {}) and "今天" in text:
        fb.setdefault("recovery_date", as_of)
    rides = course_history.eligible(store, as_of)
    if activity_id is not None and (activity_id not in rides or ride_date and rides[activity_id]["date"] != ride_date):
        raise ValueError("eligible activity on stated date required")
    if "recovery" in fb and not fb.get("recovery_date"):
        return {"recorded":False, "needs":"recovery_date"}
    if (ride_date and not activity_id and (session_id is not None or event_id is not None)
            and outcome in ("completed","substituted")):
        matches = [{k:r.get(k) for k in ("id","date","start_local","duration_s","normalized_power_w")}
                   for r in rides.values() if r["date"]==ride_date]
        if len(matches)!=1:
            return {"recorded":False, "needs":"activity_id", "candidates":matches}
        activity_id = matches[0]["id"]
    if session_id is not None:
        block = coaching.record(store, session_id, as_of, outcome, activity_id, fb)
        return {"recorded": True, "session_id": session_id, "revision": block["revision"],
                "external_write_enabled": False}
    if event_id is not None:
        known = latest(store, as_of, "course_feedback").get(event_id, {})
        cached = icu_calendar._record(store) or {}
        course = next((r for r in cached.get("history_workouts", []) + (cached.get("snapshot") or {}).get("workouts", [])
                       if r["event_id"] == event_id), known.get("course"))
        if course:
            if not outcome and not known:
                return {"recorded": False, "needs": "explicit_course_outcome"}
            return course_history.record(store, event_id, as_of, outcome or known["outcome"], activity_id, fb)
        if not activity_id and not ride_date or outcome == "skipped":
            return {"recorded": False, "needs": "cached_course_or_actual_ride"}
    if outcome == "skipped" or outcome not in (None, "substituted", "completed", "attempted"):
        raise ValueError("invalid ride outcome")
    if not activity_id:
        if not ride_date and ("今天" not in text or "recovery" in fb):
            return {"recorded": False, "needs": "ride_date_or_activity_id"}
        matches = [{k:r.get(k) for k in ("id", "date", "start_local", "duration_s", "normalized_power_w")}
                   for r in rides.values() if r["date"] == (ride_date or as_of)]
        if len(matches) != 1:
            return {"recorded": False, "needs": "activity_id", "candidates": matches}
        activity_id = matches[0]["id"]
    old = latest(store, as_of).get(activity_id, {})
    fb = {**old.get("feedback", {}), **fb}
    course_history.validate_feedback(fb, rides[activity_id], as_of)
    scope = icu_calendar._scope()
    key = sha256(f"{scope}/{activity_id}/{as_of}".encode()).hexdigest()
    row = {"id":key, "scope":scope, "activity_id":activity_id, "reported_as_of":as_of,
           "outcome":outcome or old.get("outcome", "observed"), "feedback":fb,
           "reported_event_id":event_id or old.get("reported_event_id")}
    store.put_many("ride_feedback", [row])
    return {"recorded":True, "activity_id":activity_id, "date":rides[activity_id]["date"],
            "outcome":row["outcome"], "feedback":fb, "course_verified":False, "external_write_enabled":False}
