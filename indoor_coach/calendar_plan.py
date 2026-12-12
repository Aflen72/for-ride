"""Read-only calendar reservations for the rolling cycling plan."""
from datetime import timedelta
from math import ceil
from . import fueling
from .metrics import _num
from .training import RIDE_SPORTS


def _event(course, ftp):
    from .coach_guidance import course_profile
    cycling = str(course.get("sport") or "").lower() in RIDE_SPORTS
    profile = course_profile(course, ftp)
    segments = profile["segments"]
    minutes = profile["duration_minutes"]
    if not minutes or minutes < 0:
        minutes = None
    load = _num(course.get("planned_load"))
    load_range, basis = None, "unknown"
    matched = (minutes and segments and not profile["unknown"]
               and abs(sum(s["minutes"] for s in segments)-minutes) < 1/60)
    if load is not None and load > 0:
        load_range, basis = [load, load], "icu_planned_load"
    elif matched and ftp and all(s["minutes"] > 0 and min(s["power_w"]) >= 0 for s in segments):
        load_range = [sum(s["minutes"]/60*(s["power_w"][i]/ftp)**2*100 for s in segments)
                      for i in (0,1)]
        basis = "structured_power_estimate"
    kind = profile["kind"] if cycling else "other_sport"
    if kind == "endurance" and not matched:
        kind = "mixed_or_unknown"
    return {"event_id":course["event_id"], "name":course.get("name"), "date":course["date"],
            "sport":course.get("sport"), "cycling":cycling, "kind":kind,
            "duration_minutes":minutes, "load_range":load_range, "load_basis":basis,
            "power_w":segments[0]["power_w"] if matched and len(segments)==1 else None,
            "work_minutes":profile["work_minutes"] if matched else 0,
            "low_minutes":sum(s["minutes"] for s in segments if s["power_w"][1] <= .75*ftp)
                          if matched and ftp else 0}


class Reservations:
    """Only future calendar slots consume a future budget. Never credit completion."""
    def __init__(self, calendar, dates, ftp, end=None):
        self.by_date = {}
        self.today_hard = False
        self.events = []
        self.issues = []
        self.indices = set()
        index = {d.isoformat():i for i,d in enumerate(dates)}
        seen = set()
        for course in (calendar or {}).get("workouts", []):
            stamp = course["date"]
            if end and stamp > end or course["event_id"] in seen:
                continue
            seen.add(course["event_id"])
            event = _event(course, ftp)
            if stamp not in index:
                if (stamp == (dates[0]-timedelta(days=1)).isoformat()
                        and not course.get("paired_activity_id") and event["kind"]=="quality"):
                    self.today_hard = True
                continue
            self.by_date.setdefault(stamp, []).append(event)
            self.indices.add(index[stamp])
            if event["cycling"]:
                self.events.append(event)
        self.minutes = sum(e["duration_minutes"] or 0 for e in self.events)
        self.quality = sum(e["kind"]=="quality" for e in self.events)
        self.work = sum(e["work_minutes"] for e in self.events)
        self.low = sum(e["low_minutes"] for e in self.events)
        self.unknown_minutes = sum(e["duration_minutes"] is None for e in self.events)
        self.unknown_load = sum(e["load_range"] is None for e in self.events)
        self.load = [sum(e["load_range"][i] for e in self.events if e["load_range"]) for i in (0,1)]
        self.uncertain = any(e["kind"]=="mixed_or_unknown" for e in self.events)

    def reserve(self, dates, caps, minutes, sessions, load):
        """Reserve estimates separately from known totals. Unknowns never imply zero cost."""
        for i in self.indices:
            scheduled = sum(e["duration_minutes"] or 0 for e in self.by_date[dates[i].isoformat()] if e["cycling"])
            if scheduled > caps[i]:
                self.issues.append("icu_exceeds_day_availability")
            caps[i] = 0
        if self.quality:
            self.issues.append("icu_quality_already_scheduled")
        if self.uncertain:
            self.issues.append("icu_intensity_unresolved")
        if self.unknown_minutes:
            self.issues.append("icu_duration_estimated_for_budget")
        if self.unknown_load:
            self.issues.append("icu_load_unknown")
        if self.minutes > minutes or len(self.events)>sessions or load is not None and self.load[1] > load:
            self.issues.append("icu_exceeds_week_budget")
        slots = max(1,sessions)
        held_minutes = ceil(self.minutes+self.unknown_minutes*minutes/slots)
        held_load = self.load[1]
        if load is not None:
            for e in self.events:
                if e["load_range"] is None:
                    fraction = (e["duration_minutes"] or 0)/max(1,minutes)
                    held_load += load*max(1/slots, fraction)
        self.summary = {
            "fixed_dates":sorted(self.by_date), "fixed_sessions":len(self.events),
            "fixed_minutes":self.minutes, "fixed_quality_sessions":self.quality,
            "unknown_duration_count":self.unknown_minutes, "unknown_load_count":self.unknown_load,
            "fixed_known_load_range":[round(v,2) for v in self.load],
            "reserved_minutes":held_minutes, "reserved_load":round(held_load,2) if load is not None else None,
            "minutes_before_reservation":minutes, "sessions_before_reservation":sessions,
            "load_before_reservation":round(load,2) if load is not None else None,
            "issues":list(dict.fromkeys(self.issues))}
        return (max(0,minutes-held_minutes), max(0,sessions-len(self.events)),
                max(0,load-held_load) if load is not None else None)

    def merge(self, week):
        result = []
        for day in week:
            events = self.by_date.get(day["date"])
            if not events:
                result.append({**day, "source":"rest" if day["kind"]=="rest" else "suggested"})
                continue
            if day["kind"] != "rest":
                raise ValueError("new session overlaps an ICU reservation")
            result.append({"date":day["date"],"kind":events[0]["kind"] if len(events)==1 else "calendar",
                           "duration_minutes":sum(e["duration_minutes"] or 0 for e in events if e["cycling"]),
                           "source":"icu","fixed":True,"events":events,"steps":[]})
        return result


def preview(plan):
    volume = plan["planning_limits"]["volume_evidence"]
    out = {key:plan[key] for key in ("planned_minutes","sessions","week_plan","constraint_reasons",
            "planned_intensity","fueling","calendar_commitments","planned_tss_proxy_range","quality_work_minutes",
            "weekly_target_minutes","unmet_target_minutes","availability_confirmed") if key in plan}
    out["history_reference"]={k:volume.get(k) for k in ("coverage","reference_minutes","reference_window")}
    return out


def _watts(power):
    if not power:
        return ""
    lo,hi = power
    return f" @{lo:g} W" if lo==hi else f" @{lo:g}–{hi:g} W"


def compact(plan):
    from .coach_guidance import _prescription_text
    from .planning import QUALITY
    labels = {"endurance":"耐力骑","easy":"轻松骑","tempo":"甜点","quality":"短间歇","threshold":"阈值"}
    rows = []
    for day in plan["week_plan"]:
        stamp = day["date"]
        if day.get("fixed"):
            for e in day["events"]:
                label = str(e["name"] or labels.get(e["kind"],"已有课程")).replace("|","／").replace("\n"," ")
                rows.append({"date":stamp,"source":"icu","event_id":e["event_id"],"kind":e["kind"],
                             "minutes":e["duration_minutes"],"work":label,"power_w":e["power_w"]})
            continue
        kind = day["kind"]
        if kind=="rest":
            continue
        steady = next((s["power_w"] for s in day["steps"] if s["label"]=="steady"),None)
        work = (labels[kind]+" "+_prescription_text(day).split("，整节")[0] if kind in QUALITY else
                labels.get(kind,kind)+("，主体"+_watts(steady) if steady else ""))
        rows.append({"date":stamp,"source":"suggested","kind":kind,"minutes":day["duration_minutes"],"work":work})
    return {"minutes":plan["planned_minutes"],"sessions":rows,
            "fueling":fueling.compact(plan.get("fueling",[])),
            "rest_dates":[w["date"] for w in plan["week_plan"] if w["kind"]=="rest"],
            "load_range":plan.get("planned_tss_proxy_range"),
            "calendar_commitments":plan.get("calendar_commitments")}


def _steps(ride):
    """Describe actual step order, including recovery durations and ramps."""
    steps = ride["steps"]
    def show(step):
        return f"{step['duration_minutes']:g} 分钟"+_watts(step.get("power_w"))
    def sequence(items):
        return " → ".join(show(s) for s in items)
    efforts = [i for i,s in enumerate(steps) if s["label"]=="effort"]
    if not efforts:
        names = {"warmup":"热身","steady":"主体","cooldown":"冷身"}
        return " → ".join(names.get(s["label"], "")+show(s) for s in steps)
    first,last = efforts[0],efforts[-1]
    parts = []
    if first:
        parts.append("热身 "+sequence(steps[:first]))
    sets = [show(steps[i]) for i in efforts]
    rests = [sequence(steps[a+1:b]) for a,b in zip(efforts,efforts[1:])]
    if len(set(sets))==1 and len(set(rests))<=1:
        parts.append(f"工作段 {len(sets)}×{sets[0]}")
        if rests and rests[0]:
            parts.append("组间 "+rests[0])
    else:
        parts.append("工作与恢复 "+sequence(steps[first:last+1]))
    if last+1<len(steps):
        parts.append("收尾 "+sequence(steps[last+1:]))
    return "，".join(parts)


def human(plan):
    view = compact(plan)
    totals = view.get("calendar_commitments") or {}
    minutes = view["minutes"]
    title = "已知时长" if totals.get("unknown_duration_count") else "骑行合计"
    lines = [f"**{len(plan['week_plan'])} 天训练安排，{title} {minutes:g} 分钟**",
             "", "| 日期 | 来源 | 训练内容 | 时长 |", "|---|---|---|---:|"]
    for day in plan["week_plan"]:
        stamp = day["date"]
        if day["kind"] == "rest":
            lines.append(f"| {stamp} | — | 休息 | — |")
        for item in view["sessions"]:
            if item["date"] != stamp:
                continue
            origin = "ICU 原课" if item["source"]=="icu" else "建议补排"
            duration = f"{item['minutes']:g} 分钟" if item["minutes"] is not None else "待确认"
            lines.append(f"| {stamp} | {origin} | {item['work']} | {duration} |")
    lines.append("")
    supplements = [w for w in plan["week_plan"] if w.get("source")=="suggested"]
    if supplements:
        lines.extend(["**补排课执行步骤**",""])
        lines.extend(f"- {w['date']}　{_steps(w)}" for w in supplements)
        lines.append("")
    if totals:
        lines.append(f"保留 {totals['fixed_sessions']} 节 ICU 骑行，补排 {totals['added_sessions']} 节，共新增 {totals['added_minutes']:g} 分钟。")
    if view["load_range"]:
        lo,hi = view["load_range"]
        period = "全周" if len(plan["week_plan"])==7 else "剩余日期"
        lines.append(f"{period}预计骑行负荷 {lo:g}–{hi:g} TSS。")
    basis = (plan.get("history_reference") or (plan.get("planning_limits") or {}).get("volume_evidence") or {})
    window = basis.get("reference_window")
    if totals and window and basis.get("coverage")=="incomplete":
        lines.append(f"时长参考 {window['start']} 至 {window['end']} 实骑 {basis['reference_minutes']:.1f} 分钟。")
    issues = totals.get("issues", [])
    if "icu_exceeds_week_budget" in issues or "icu_exceeds_day_availability" in issues:
        lines.append("原课已超出当前时间或负荷预算，保留原安排，超出部分需复核。")
    if totals.get("unknown_duration_count") or totals.get("unknown_load_count"):
        lines.append("原课部分时长或负荷缺失，排课时已预留预算。")
    if "icu_intensity_unresolved" in issues:
        lines.append("已有骑行强度待确认，本轮只补低强度骑行。")
    if plan.get("availability_confirmed") is False and view["sessions"]:
        lines.append("尚未设置可骑日期，补排日期按每天可用试排。")
    lines.extend(fueling.human(plan.get("fueling",[])))
    return "\n".join(lines)


def incomplete(calendar):
    """A failed refresh or incomplete date range cannot establish open dates."""
    import os
    status = (calendar or {}).get("status")
    return status in ("failed","window_not_covered") or (status=="not_synced" and bool(os.environ.get("INTERVALS_API_KEY")))


def attach(store, analysis, as_of, review, goal):
    """Use the same planner for daily output, cached review and block previews."""
    from . import coaching
    from .planning import recommend
    calendar = analysis.get("icu_calendar") or {}
    if (incomplete(calendar)
            or analysis["data_review"]["recommendation_permission"]=="needs_data"):
        return review
    plan = None
    if review["status"]=="no_active_block":
        plan = recommend(analysis,analysis.get("ftp_w"),as_of,goal=goal)
    elif calendar.get("workouts") and review["status"]=="active":
        plan = coaching.update(store,analysis,as_of,goal,apply=False).get("plan")
    if plan:
        review["week_preview"] = preview(plan)
        if plan.get("calendar_commitments"):
            if review.get("next_session") and review["next_session"]["date"] > as_of:
                review["saved_next_session"] = review.pop("next_session")
                review["next_session"] = None
            review["next_step"] = "按原日历执行已有课，补排课为本地建议。"
    return review
