"""Existing-course advice; generated templates are not athlete capacity ceilings."""
from copy import deepcopy
from datetime import date
from .metrics import _num
from .quality import assess as assess_quality
from .planning import workout, _duration, _volume_reference
from .icu_calendar import _step_lines
from . import course_history, ride_history, sleep_rhythm, difficulty, fueling

VERSION = "guidance-4"
RECOVERY_ACTIONS = {
    "no_current_concern": "按计划训练，维持本轮剂量。",
    "isolated_signal": "维持训练安排，开练时结合热身和首组表现调整。",
    "acute_concern": "今天先轻松骑，质量课延后一天再评估。",
    "persistent_subjective": "今天轻松骑或休息，本周剩余训练量先降至原预算的 85%。",
    "persistent_corroboration": "今天轻松骑或休息，本周剩余训练量先降至原预算的 75%。",
    "symptoms": "今天休息，暂停质量课，先处理已报告的身体不适。",
    "insufficient_current": "开练前补充当前体感，再确定本次执行。",
}


def _bounds(value):
    if not isinstance(value, dict):
        return None
    start, end = _num(value.get("start")), _num(value.get("end"))
    if start is not None and end is not None:
        return min(start,end),max(start,end)
    v = _num(value.get("value"))
    return (v,v) if v is not None else None


def course_profile(course, ftp):
    """Read native repetitions/ranges; preserve unknown timing and power."""
    segments, unknown = [], []
    def walk(steps, multiplier=1):
        for step in steps:
            reps = step.get("reps",1)
            if type(reps) is not int or reps < 1:
                unknown.append("repetition_count")
                continue
            if step.get("steps"):
                walk(step["steps"],multiplier*reps)
                continue
            seconds = _num(step.get("duration"))
            if seconds is None or step.get("until_lap_press"):
                unknown.append("step_duration")
                continue
            raw = step.get("power") or {}
            units = str(raw.get("units") or "").lower()
            bounds = _bounds(raw) if units in ("w","watts") else _bounds(step.get("_power"))
            if bounds is None and units == "%ftp" and ftp:
                values = _bounds(raw)
                if values: bounds = tuple(v*ftp/100 for v in values)
            if bounds is None or step.get("freeride") or step.get("maxeffort"):
                unknown.append("step_power")
                continue
            segments.append({"minutes":seconds/60*multiplier*reps, "power_w":list(bounds)})
    walk((course.get("workout_doc") or {}).get("steps") or [])
    if not segments:
        unknown.append("structured_power_steps")
    work = [s for s in segments if ftp and s["power_w"][0]/ftp >= .8]
    peak = max((s["power_w"][1] for s in segments),default=None)
    low_only = bool(ftp and segments and not unknown and peak <= .75*ftp)
    duration=course["duration_s"]/60 if course.get("duration_s") is not None else sum(s["minutes"] for s in segments) if segments and not unknown else None
    return {"duration_minutes":duration,
            "kind":"endurance" if low_only else "quality" if ftp and peak and peak >= .8*ftp else "mixed_or_unknown",
            "peak_power_w":peak,"peak_ftp_pct":round(peak/ftp*100,1) if peak is not None and ftp else None,
            "work_minutes":round(sum(s["minutes"] for s in work),2),
            "work_power_w":[min(s["power_w"][0] for s in work),max(s["power_w"][1] for s in work)] if work else None,
            "segments":segments,"unknown":sorted(set(unknown))}


def _prescription_text(p):
    bouts = [s for s in p["steps"] if s["label"]=="effort"]
    if bouts:
        durations = [s["duration_minutes"] for s in bouts]
        dose = f"{len(bouts)}×{durations[0]:g} 分钟" if len(set(durations))==1 else "+".join(map(str,durations))+" 分钟"
        power = bouts[0].get("power_w")
        dose += (f" @{power[0]:g} W" if power[0]==power[1] else f" @{power[0]:g}–{power[1]:g} W") if power else ""
        return dose+f"，整节 {p['duration_minutes']:g} 分钟"
    power = next((s.get("power_w") for s in p["steps"] if s["label"]=="steady"),None)
    return f"轻松骑 {p['duration_minutes']} 分钟"+(f"，主体 {power[0]}–{power[1]} W" if power else "，以能完整交谈的体感骑行")


def _recommend_course(course, analysis, assessment, day, longest, cap):
    ftp = analysis.get("ftp_w")
    profile = course_profile(course,ftp)
    delta = (date.fromisoformat(course["date"])-day).days
    near = 0 <= delta <= 1
    recovery = assessment["recovery"]["decision"]
    result = {"event_id":course["event_id"],"date":course["date"],"name":course.get("name"),
              "profile":profile,"action":"keep","recommendation":"保留原课。","reason":[],
              "suggested_workout":None,"execution_steps":[],"scope":"next_session" if near else "future_session",
              "recheck_on":course["date"]}
    if str(course.get("sport") or "").lower() not in ("ride","virtualride","cycling","indoorcycling","indoor cycling","virtual cycling"):
        result.update(action="outside_scope",recommendation="保留这节非骑行课程，骑行建议单独列出。")
        return result
    if course.get("paired_activity_id"):
        result.update(action="review_completed",recommendation="先复盘已配对的骑行，今天无需重复执行这节课。",
                      reason=["平台已关联活动 "+str(course["paired_activity_id"])+"。"])
        return result
    minutes = int(profile["duration_minutes"]) if profile["duration_minutes"] is not None else None
    is_quality = profile["kind"]=="quality"
    response = analysis.get("training_response") or {}
    reported_concern = response.get("decision")=="hold" and response.get("reason")=="recovery_or_symptom_concern"
    pause_quality = recovery["quality_policy"]=="pause_until_review" or reported_concern
    if not near:
        if is_quality:
            result["recommendation"]="保留原课，执行前复核当日恢复和前一节完成情况。"
            result["reason"]=["未来课程在执行日评估，当前状态不直接改写后续课程。"]
        elif profile["kind"]=="endurance" and longest and minutes is not None and minutes <= longest:
            result["recommendation"]="按原计划完成耐力骑。"
            result["reason"]=[f"计划 {minutes} 分钟，近期已完成最长 {longest:.0f} 分钟。"]
        else:
            result["recommendation"]="保留安排，开练前确认课程内容与可用时间。"
        return result
    if recovery["state"]=="symptoms" or reported_concern and response.get("concern_type")=="symptoms":
        result.update(action="rest",recommendation="本次休息，暂停这节训练。",reason=["已报告疾病或疼痛，先处理不适。"])
        return result
    if pause_quality and is_quality or recovery["state"] in ("acute_concern","persistent_subjective","persistent_corroboration"):
        result.update(action="easy",recommendation="本次改做轻松骑，质量课待恢复后再安排。",
                      reason=["近期课程反馈尚未恢复，先复核当前恢复。" if reported_concern else RECOVERY_ACTIONS[recovery["state"]]],recheck_on=recovery["reassess_on"])
    elif recovery["state"]=="insufficient_current":
        result.update(action="check_in",recommendation="保留原课；开练前确认今天是否恢复、有无不适，再确定执行。",
                      reason=["当前恢复记录缺失，需要一次当前体感反馈。"])
        return result
    elif profile["kind"]=="endurance":
        if minutes is not None and longest and minutes <= longest:
            result.update(recommendation="按原计划完成耐力骑。",
                          reason=[f"计划 {minutes} 分钟在近期已完成的 {longest:.0f} 分钟内。"])
            return result
        if minutes is not None and longest and minutes > longest:
            p=workout(date.fromisoformat(course["date"]),"endurance",ftp,max(20,int(longest)))
            result.update(action="adjust",recommendation=f"本次耐力骑先做到 {p['duration_minutes']} 分钟。",
                          reason=["先稳住近期已完成的单次时长。"],suggested_workout=p)
            return result
        result.update(action="easy",recommendation="先用轻松骑建立可重复的训练节奏。",
                      reason=["近期尚无可用骑行时长作为起点。"])
    elif is_quality:
        if assessment["requested_protocol"]=="conservative":
            result.update(action="review_preference",
                          recommendation="这节质量课与你保存的低强度偏好不同；先确认是否按这节原课执行。",
                          reason=["已有课程与保存的偏好冲突，先确认本次选择。"])
            return result
        if profile["unknown"]:
            result.update(action="review_structure",recommendation="保留原课，先核对未解析的训练段。",
                          reason=["课程部分时长或功率尚未解析，需核对原课内容。"])
            return result
        power=profile["work_power_w"]
        watts=f"{power[0]:g} W" if power and power[0]==power[1] else f"{power[0]:g}–{power[1]:g} W" if power else None
        detail=f"工作段共 {profile['work_minutes']:g} 分钟 @ {watts}" if watts else f"最高功率 {profile['peak_power_w']:g} W"
        if minutes is not None: detail+=f"，整节 {minutes} 分钟"
        result.update(recommendation="按原课执行："+detail+"。",
                      reason=["采用已有课程的原定剂量。"],
                      execution_steps=deepcopy((course.get("workout_doc") or {}).get("steps") or []))
        if recovery["state"]=="isolated_signal":
            result["reason"].append("当前是单项短期波动；先按原课开练，再用热身和首组表现决定后续执行。")
        return result
    else:
        result.update(action="review_structure",recommendation="保留原课，先核对课程功率和训练段。",
                      reason=["课程结构或当前 FTP 缺失，需核对原课强度。"])
        return result
    if result["action"]=="easy":
        available = min(minutes if minutes is not None else 30, _duration("easy"), cap)
        if available >= 20:
            p=workout(date.fromisoformat(course["date"]),"easy",ftp,available)
            result["suggested_workout"]=p
            result["recommendation"]=_prescription_text(p)+"。"
    return result


def build(analysis, goal=None):
    day=date.fromisoformat(analysis.get("requested_as_of") or analysis["as_of"])
    ftp=analysis.get("ftp_w")
    assessment=assess_quality(analysis,day,ftp,(goal or {}).get("preferred_protocol") or "auto")
    decision=assessment["recovery"]["decision"]
    cap,_,basis,volume=_volume_reference(analysis.get("training_history") or {},day,goal or {})
    calendar=analysis.get("icu_calendar") or {}
    courses=[_recommend_course(c,analysis,assessment,day,volume["longest_observed_session_minutes"],cap)
             for c in calendar.get("workouts",[]) if c["date"]>=day.isoformat()]
    execution_history=analysis.get("course_execution") or {}
    verified=(analysis.get("training_response") or {}).get("verified_prescriptions",[])
    recent=(analysis.get("training_response") or {}).get("recent_execution_feedback")
    for advice in courses:
        raw=next(c for c in calendar["workouts"] if c["event_id"]==advice["event_id"])
        try:
            target=course_history.prescription(raw,ftp)
        except ValueError:
            target=None
        if not target or advice["action"]!="keep":
            continue
        effort_signature=lambda p:[(s["duration_minutes"],s["power_w"]) for s in p["steps"] if s["label"]=="effort"]
        matching=[r for r in verified if effort_signature(r["prescription"])==effort_signature(target)]
        reference=max(matching,key=lambda r:r["date"],default=None)
        if reference:
            advice["completed_reference"]={"date":reference["date"],"session_id":reference["session_id"]}
            advice["reason"].append(reference["date"]+" 已完成相同工作段，采用已有完成剂量。")
        if reference and recent and recent.get("kind")==target["kind"] and recent["feedback"].get("difficulty")=="too_hard" and ((recent.get("actual") or {}).get("date") or recent["date"])>=reference["date"]:
            advice["recommendation"]="重复原课工作段，暂不加量："+_prescription_text(target)+"；开练时对照热身和首组体感。"
            advice["reason"].append("近期反馈执行困难；保留已完成的剂量作为依据，本次先重复，不据此重置为入门课或削减整周。")
    next_course=next((c for c in courses if c["action"] not in ("review_completed","outside_scope")),None)
    headline=RECOVERY_ACTIONS[decision["state"]]
    if next_course and next_course["scope"]=="next_session":
        headline=next_course["date"]+"："+next_course["recommendation"]
    reasons=[]
    dims=analysis.get("dimensions") or {}
    for field,label,unit in (("sleep_hours","睡眠","小时"),("hrv_ms","HRV","ms"),("resting_hr_bpm","静息心率","bpm")):
        row=dims.get(field) or {}
        current=row.get("current")
        mean=(row.get("reference") or {}).get("mean")
        if current is not None and mean is not None and analysis.get("data_age_days",0)==0:
            reasons.append(f"{label} {current:g} {unit}，近期均值 {mean:.2f} {unit}。")
    ledger = analysis.get("ride_history") or {}
    week = ledger.get("last_7d")
    if week and week["count"]:
        reasons.append(f"近 7 天（{week['start']} 至 {week['end']}）记录 {week['count']} 次骑行，共 {week['known_minutes']:.1f} 分钟。")
    elif volume["reference_minutes"] is not None:
        window=volume["reference_window"]
        reasons.append(f"排课参考区间 {window['start']} 至 {window['end']}，已记录 {volume['reference_minutes']:.1f} 分钟骑行。")
    history = course_history.evidence_text(execution_history)
    for session in execution_history.get("sessions", []):
        if session.get("status") != "attempted":
            continue
        blocks = session.get("interval_execution", {}).get("blocks", [])
        powers = [b.get("mean_power_w") for b in blocks if b.get("label")=="effort"]
        if powers and all(x is not None for x in powers):
            target = _prescription_text(session["prescription"])
            history.append(session["actual"]["date"]+" 尝试 "+target+"，分组均功率 "+"、".join(f"{w:g}" for w in powers)+" W。")
    response = analysis.get("training_response") or {}
    reference = (response.get("current_target") or {}).get("prescription")
    if (reference and response.get("decision")=="repeat"
            and decision["state"] in ("no_current_concern","isolated_signal")
            and not any(c["profile"]["kind"]=="quality" and c["action"]!="review_completed" for c in courses)):
        history.append("下次同类质量课先重复 "+_prescription_text(reference)+"，完成后再评估加量。")
    profile = (next_course or {}).get("profile") or {}
    endurance = profile.get("kind")=="endurance"
    if next_course and endurance and next_course["action"]=="keep" and next_course["scope"]=="next_session":
        segments = profile["segments"]
        if len(segments)==1:
            lo,hi = segments[0]["power_w"]
            target = f"{lo:g}" if lo==hi else f"{lo:g}–{hi:g}"
            headline = f"{next_course['date']} 按原计划完成耐力骑，{profile['duration_minutes']:g} 分钟 @{target} W。"
            next_course["recommendation"]=f"按原计划完成耐力骑，{profile['duration_minutes']:g} 分钟 @{target} W。"
        else:
            next_course["execution_steps"] = deepcopy(next(c for c in calendar["workouts"] if c["event_id"]==next_course["event_id"]).get("workout_doc",{}).get("steps",[]))
    execution="各组均匀输出，以稳定完成最后一组为准。热身明显比平时吃力时改轻松骑，工作段持续掉功率或动作失控时结束间歇。"
    followup="骑完自动核对工作段。遇到困难时，补一句哪组开始吃力或为何中断。"
    if next_course and next_course["action"]=="keep" and next_course["profile"]["kind"]=="quality" and decision["state"]=="isolated_signal":
        execution="先完成原定热身，再按原功率做首组；首组输出稳定、体感与平时相近就继续剩余组。持续掉功率或体感明显异常时，再缩短本次工作段。"
    if endurance or next_course and next_course["action"]=="easy":
        execution="保持能完整交谈的节奏，前段稳住功率，后半程对照同功率下的心率和体感。明显吃力就降功率，结束前轻松收尾。"
        followup="时长和功率自动读取。若后程吃力，说一句从何时开始、当时的体感或补给即可。"
    elif not next_course or profile.get("kind")=="mixed_or_unknown":
        execution="按下一节课的目标控制节奏，开练时确认体感。"
        followup="骑完刷新记录，有换课或体感异常时补一句原因即可。"
    if decision["state"]=="symptoms" or next_course and next_course["action"]=="rest":
        execution="今天休息，先处理不适，明天更新恢复情况。"
        followup="记录不适是否缓解，再恢复训练；明显胸痛、晕厥或异常呼吸困难时及时就医。"
    return {"version":VERSION,"as_of":day.isoformat(),"headline":headline,
            "reasons":reasons,"courses":courses,
            "sleep_notes":sleep_rhythm.describe(analysis.get("sleep_rhythm")),
            "difficulty_notes":difficulty.describe(analysis.get("difficulty_review") or {}),
            "course_fueling":[f for c in courses if (f:=fueling.for_course(c))],
            "execution_history":history, "actual_review":ride_history.describe(ledger),
            "week_focus":"保留日历原课，按剩余时间与负荷安排其他训练。" if courses and decision["weekly_factor"]==1
                         else RECOVERY_ACTIONS[decision["state"]],
            "volume_reference":volume,"quality_assessment":assessment,"quality_assessment_scope":"new_plan_generation",
            "execution_check":execution,
            "followup":followup,"remote_courses_changed":False,
            "policy_basis":"Existing course doses are preserved unless current recovery concerns or an explicit course/preference issue require intervention. New-plan candidates are not dose or capacity ceilings for existing courses. Advice does not mutate ICU courses."}


def human(guidance, include_courses=True):
    if not guidance:
        return []
    lines=["**教练建议**："+guidance["headline"]]
    if guidance.get("reasons"):
        lines.append("依据："+" ".join(guidance["reasons"]))
    if guidance.get("actual_review"):
        lines.extend(["", "**最近骑行与对比**"]+["- "+line for line in guidance["actual_review"]])
    if guidance.get("execution_history"):
        lines.extend(["", "**训练履历**"]+["- "+line for line in guidance["execution_history"]])
    if guidance.get("difficulty_notes"):
        lines.extend(["","**训练难点复盘**"]+["- "+line for line in guidance["difficulty_notes"]])
    if guidance.get("sleep_notes"):
        lines.extend(["","**睡眠节律**","".join(guidance["sleep_notes"]),""])
    if include_courses and guidance.get("courses") and (len(guidance["courses"]) > 1 or
            guidance["courses"][0]["scope"]!="next_session" or guidance["courses"][0]["profile"]["kind"]!="endurance"):
        lines.extend(["", "| 日期 | 已有课程 | 执行建议 |", "|---|---|---|"])
        for c in guidance["courses"]:
            name=(c.get("name") or "未命名课程").replace("|","／").replace("\n"," ")
            lines.append(f"| {c['date']} | {name} | {c['recommendation']} |")
        lines.append("")
        lines.append("**本周重点**："+guidance["week_focus"])
    next_course=next((c for c in guidance.get("courses",[]) if c["scope"]=="next_session" and c["action"] not in ("review_completed","outside_scope")),None)
    if next_course:
        if next_course.get("reason"):
            lines.append("**本次判断**："+" ".join(next_course["reason"]))
        prescription=next_course.get("suggested_workout") or {}
        if prescription.get("steps"):
            labels={"warmup":"热身","effort":"工作段","recovery":"组间恢复","steady":"轻松续骑","cooldown":"冷身"}
            lines.extend(["", "| 段落 | 时长 | 功率 |", "|---|---:|---:|"])
            for step in prescription["steps"]:
                power=step.get("power_w")
                target=f"{power[0]}–{power[1]} W" if power else "轻松、能交谈"
                lines.append(f"| {labels.get(step['label'],step['label'])} | {step['duration_minutes']} 分钟 | {target} |")
            lines.append("")
        elif next_course["action"]=="keep" and next_course.get("execution_steps"):
            lines.extend(["", "**本次原课步骤**", ""])
            lines.extend(_step_lines(next_course["execution_steps"]))
            lines.append("")
    lines.append("**执行要点**："+guidance["execution_check"])
    lines.append("**下次反馈**："+guidance["followup"])
    return lines
