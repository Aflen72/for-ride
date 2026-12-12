"""Seven-day drafts constrained by availability and recorded training history."""
from datetime import date, timedelta
from copy import deepcopy
from itertools import combinations
from statistics import mean
from math import ceil

from . import fueling
from .metrics import _num
from .calendar_plan import Reservations
from .protocols import PROTOCOLS, validate_goal, resolve, protocol_summary, training_objective
from .quality import assess as assess_quality, WORK_FRACTION_CAP

VERSION = "planning-12"
QUALITY = {"quality", "tempo", "threshold"}

WORKOUT_BLOCKS = {
    "easy": [("warmup", 10, .45, .55), ("steady", 25, .55, .65), ("cooldown", 5, .4, .5)],
    "endurance": [("warmup", 10, .45, .55), ("steady", 40, .6, .7), ("cooldown", 5, .4, .5)],
    "quality": [("warmup", 15, .5, .6),
                ("effort", 4, .95, 1.05), ("recovery", 3, .45, .55),
                ("effort", 4, .95, 1.05), ("recovery", 3, .45, .55),
                ("effort", 4, .95, 1.05), ("recovery", 3, .45, .55),
                ("effort", 4, .95, 1.05), ("cooldown", 5, .4, .5)],
    "tempo": [("warmup", 15, .5, .6),
              ("effort", 8, .88, .92), ("recovery", 4, .45, .55),
              ("effort", 8, .88, .92), ("recovery", 4, .45, .55),
              ("effort", 8, .88, .92), ("cooldown", 5, .4, .5)],
    "threshold": [("warmup", 15, .5, .6),
                  ("effort", 12, .95, 1.02), ("recovery", 5, .45, .55),
                  ("effort", 12, .95, 1.02), ("recovery", 5, .45, .55),
                  ("effort", 12, .95, 1.02), ("cooldown", 5, .4, .5)],
}

ENTRY_WORKOUT_BLOCKS = {
    "tempo": [("warmup", 15, .5, .6), ("effort", 8, .88, .92),
              ("recovery", 4, .45, .55), ("effort", 8, .88, .92), ("cooldown", 5, .4, .5)],
    "threshold": [("warmup", 15, .5, .6), ("effort", 8, .95, 1.02),
                  ("recovery", 4, .45, .55), ("effort", 8, .95, 1.02), ("cooldown", 5, .4, .5)],
    "quality": [("warmup", 15, .5, .6), ("effort", 4, .95, 1.05), ("recovery", 3, .45, .55),
                ("effort", 4, .95, 1.05), ("recovery", 3, .45, .55),
                ("effort", 4, .95, 1.05), ("cooldown", 5, .4, .5)],
}

EFFORT_TEXT = {
    "warmup": "easy spin; only raise it if it feels comfortable",
    "steady": "comfortable conversational pace; reduce if this feels hard",
    "effort": "hard but repeatable; hold every rep the same and stop the set if form breaks",
    "recovery": "very easy spin between efforts",
    "cooldown": "easy spin",
}


def _blocks(kind, dose):
    base, _, level = dose.partition("+")
    blocks = ENTRY_WORKOUT_BLOCKS[kind] if base == "entry" and kind in QUALITY else WORKOUT_BLOCKS[kind]
    if not level or kind not in QUALITY:
        return blocks
    if not level.isdecimal():
        raise ValueError("progression level must be a non-negative integer")
    # Keep repetitions, target power and recoveries; progress only work duration.
    increment = int(level)*(1 if kind == "quality" else 2)
    return [(label, minutes+increment if label == "effort" else minutes, lo, hi)
            for label, minutes, lo, hi in blocks]


def _duration(kind, dose="standard"):
    return sum(b[1] for b in _blocks(kind, dose))


def workout(day, kind, ftp, minutes=0, dose="standard"):
    if kind == "rest":
        return {"date": day.isoformat(), "kind": kind, "duration_minutes": 0, "steps": [],
                "purpose": "Rest or unavailable; reassess before the next session"}
    if kind in QUALITY:
        blocks = list(_blocks(kind, dose))
        if minutes < _duration(kind, dose):
            raise ValueError("quality session cannot fit without changing prescribed work")
        extra = minutes - _duration(kind, dose)
        if extra:
            blocks.insert(-1, ("steady", extra, .55, .65))
    else:
        if minutes < 20:
            raise ValueError("active sessions require at least 20 available minutes")
        fractions = (.55, .65) if kind == "easy" else (.6, .7)
        blocks = [("warmup", 10, .45, .55), ("steady", minutes-15, *fractions),
                  ("cooldown", 5, .4, .5)]
    # Export supports at most 120 minutes per step; preserve the dose when splitting.
    blocks = [(label, min(120, duration-offset), lo, hi)
              for label, duration, lo, hi in blocks for offset in range(0, duration, 120)]
    steps = [{"label": label, "duration_minutes": duration, "ftp_fraction": [lo, hi],
              "power_w": [round(ftp*lo), round(ftp*hi)] if ftp else None,
              "effort": EFFORT_TEXT[label]} for label, duration, lo, hi in blocks]
    return {"date": day.isoformat(), "kind": kind, "duration_minutes": sum(s["duration_minutes"] for s in steps),
            "steps": steps, "dose": dose.split("+")[0] if kind in QUALITY else None,
            "progression_level": int(dose.split("+")[1]) if "+" in dose and kind in QUALITY else 0,
            "purpose": "Fixed work intervals; extra minutes are easy endurance" if kind in QUALITY
                                      else "Comfortable endurance within the available time"}



def recorded_workout(day, prescription, ftp, minutes):
    """Reuse confirmed absolute steps; availability can add easy support, not work."""
    result = deepcopy(prescription)
    required = sum(s["duration_minutes"] for s in result["steps"])
    if minutes < required:
        raise ValueError("recorded work dose cannot fit")
    if minutes == ceil(required):
        minutes = required
    if minutes > required:
        result["steps"].append({"label":"steady", "duration_minutes":minutes-required,
                                "power_w":[round(.55*ftp),round(.65*ftp)]})
    result["date"] = day.isoformat()
    result["duration_minutes"] = minutes
    for step in result["steps"]:
        step["ftp_fraction"] = [p/ftp for p in step["power_w"]]
    return result

def _tss_range(week):
    return [sum(s["duration_minutes"]/60*s["ftp_fraction"][i]**2*100
                for w in week for s in w["steps"]) for i in (0, 1)]


def _volume_reference(history, day, goal, progression=None):
    """Coverage and observed dose are different evidence; unknown days stay unknown."""
    weeks = history.get("weeks") or []
    latest = weeks[0] if weeks else {}
    complete = [w for w in weeks if w.get("complete") and w.get("minutes", 0) > 0]
    sessions = [s for s in history.get("observed_sessions", [])
                if (day-timedelta(days=27)).isoformat() <= s["date"] <= day.isoformat()]
    recent = [s for s in sessions if s["date"] >= (day-timedelta(days=13)).isoformat()]
    reference = recent or sessions
    # No multiplication of a single long ride by the requested number of sessions.
    windows = []
    for offset in range(7 if recent else 21, -1, -1):
        end = (day-timedelta(days=offset)).isoformat()
        start = (date.fromisoformat(end)-timedelta(days=6)).isoformat()
        rows = [s for s in reference if start <= s["date"] <= end]
        if not rows:
            continue
        windows.append({"start": start,
                        "end": end, "minutes": sum(s["duration_minutes"] for s in rows),
                        "tss": sum(s["tss"] for s in rows) if all(s["tss"] is not None for s in rows) else None,
                        "activity_ids": [s["id"] for s in rows]})
    observed = max(windows, key=lambda w: (w["minutes"], w["end"])) if windows else None
    growth = goal.get("max_weekly_increase_pct", 10)
    applied_growth, tss_cap = 0, None
    evidence = {"coverage": "incomplete", "observed_session_count": len(sessions),
                "recent_14_day_session_count": len(recent),
                "latest_observed_date": max((s["date"] for s in sessions), default=None),
                "latest_observed_age_days": min(((day-date.fromisoformat(s["date"])).days for s in sessions), default=None),
                "observed_seven_day_window": observed,
                "latest_week_known_minutes": history.get("latest_known_minutes", 0),
                "unknown_days_imply_rest": False}
    if latest.get("complete") and latest.get("minutes", 0) > 0:
        base = min(latest["minutes"], mean(w["minutes"] for w in complete))
        established = len(complete) >= 2
        applied_growth = growth if established else 0
        cap = int(base*(1+applied_growth/100))
        loads = [w["tss"] for w in complete if w.get("tss") is not None]
        if latest.get("tss") is not None:
            tss_cap = min(latest["tss"], mean(loads))*(1+applied_growth/100)
        basis = "min_latest_week_and_complete_week_mean" if established else "single_complete_week"
        evidence.update(coverage="complete_latest_week", reference_minutes=base,
                        reference_window={"start": latest["start"], "end": latest["end"]})
    elif latest.get("complete") and latest.get("minutes") == 0:
        cap = min(90, 30*goal.get("weekly_sessions", 3))
        if observed:
            cap = min(cap, int(observed["minutes"]))
        basis = "confirmed_rest_reentry"
        evidence.update(coverage="confirmed_rest_week", reference_minutes=0,
                        reference_window={"start": latest["start"], "end": latest["end"]})
        reference = []  # Earlier long rides do not prescribe a long return ride.
    elif observed:
        applied_growth = growth if (progression or {}).get("decision")=="progress" else 0
        cap = int(observed["minutes"]*(1+applied_growth/100))
        tss_cap = observed["tss"]*(1+applied_growth/100) if observed["tss"] is not None else None
        if applied_growth:
            evidence["growth_basis"]="confirmed_tolerated_work_and_current_recovery"
            evidence["supporting_sessions"]=progression["supporting_sessions"]
        basis = "recent_observed_seven_day_volume" if recent else "older_observed_seven_day_volume"
        evidence.update(reference_minutes=observed["minutes"],
                        reference_window={"start": observed["start"], "end": observed["end"]})
    else:
        cap = min(90, 30*goal.get("weekly_sessions", 3))
        basis = "no_measured_history_starter"
        evidence.update(coverage="no_measured_sessions", reference_minutes=None, reference_window=None)
    durations = sorted((s["duration_minutes"] for s in reference), reverse=True)
    # Only repeated long sessions shape a long-day target; a single outlier cannot.
    evidence["longest_observed_session_minutes"] = durations[0] if durations else None
    evidence["repeated_long_session_minutes"] = durations[1] if len(durations) >= 2 else None
    evidence["growth_applied_pct"] = applied_growth
    return cap, tss_cap, basis, evidence


def _schedule(ftp, dates, caps, budget, requested_sessions, recent_hard,
              quality, dose, long_target, tss_cap, easy_week, quality_delay=0, prescription=None, occupied=()):
    reasons = []
    candidates = [i for i in range(7) if caps[i] >= 20]
    n = min(requested_sessions, len(candidates), budget//20)
    # Allocate whole calendar minutes. Keep fractional work/recovery steps intact.
    quality_minutes = (ceil(prescription["duration_minutes"]) if prescription else _duration(quality, dose)) if quality else 0
    best, selected, quality_day = None, (), None
    for count in range(n, -1, -1):
        for combo in combinations(candidates, count):
            possible = [i for i in combo if quality and i >= quality_delay and caps[i] >= quality_minutes
                        and budget >= quality_minutes+20*(count-1)
                        and all((dates[i]-h).days >= 2 for h in recent_hard)
                        and sum(0 <= (dates[i]-h).days <= 6 for h in recent_hard) < 2]
            qday = max(possible, key=lambda i: (caps[i], -i)) if possible else None
            # Spread new sessions around the athlete's fixed days as well as each other.
            gaps = [b-a for a,b in zip(combo,combo[1:])]
            gaps.extend(abs(i-j) for i in combo for j in occupied)
            score = (qday is not None, count, min(gaps) if gaps else 7,
                     min(budget, sum(caps[i] for i in combo)), -sum(combo))
            if best is None or score > best:
                best, selected, quality_day = score, combo, qday
    if quality_day is not None and len(selected) < n:
        reasons.append("session_count_reduced_for_fixed_quality")
    kinds = ["rest"]*7
    for i in selected:
        kinds[i] = "easy" if easy_week or (quality_delay and i == 0) else "endurance"
    if quality_day is not None:
        kinds[quality_day] = quality
    elif quality:
        reasons.append("quality_does_not_fit_time_or_recovery_spacing")
    budgets = [quality_minutes if i == quality_day else 20 if i in selected else 0 for i in range(7)]
    # Never expand the work bouts; extra quality-day minutes are easy endurance.
    role_caps = list(caps)
    if quality_day is not None and prescription:
        # Repeat the actual course. Do not pad it to use the remaining weekly budget.
        role_caps[quality_day] = quality_minutes
    remaining = max(0, budget-sum(budgets))
    long_candidates = [i for i in selected if kinds[i] == "endurance"]
    if long_candidates and long_target is not None:
        long_day = max(long_candidates, key=lambda i: (role_caps[i], i))
        extra = min(remaining, max(0, min(role_caps[long_day], int(long_target))-budgets[long_day]))
        budgets[long_day] += extra
        remaining -= extra
    while remaining:
        room = [i for i in selected if budgets[i] < role_caps[i]]
        if not room:
            break
        i = min(room, key=lambda i: (budgets[i], i))
        extra = min(1, remaining, role_caps[i]-budgets[i])
        budgets[i] += extra
        remaining -= extra
    def make_week():
        return [recorded_workout(d, prescription, ftp, budgets[i]) if kind in QUALITY and prescription
                else workout(d, kind, ftp, budgets[i], dose) for i, (d, kind) in enumerate(zip(dates, kinds))]
    week = make_week()
    if remaining:
        if sum(role_caps[i] for i in selected) < budget:
            reasons.append("available_time_or_session_limit")
    if not candidates:
        reasons.append("no_available_session_slot")
    load_limited = False
    # Use the upper end of prescribed ranges as a transparent load proxy ceiling.
    while tss_cap is not None and _tss_range(week)[1] > tss_cap+1e-9:
        load_limited = True
        room = [i for i in selected if budgets[i] > (quality_minutes if kinds[i] in QUALITY else 20)]
        if room:
            i = max(room, key=lambda i: (kinds[i] not in QUALITY, budgets[i], i))
            budgets[i] -= 1
        else:
            q = next((i for i in selected if kinds[i] in QUALITY), None)
            if q is not None:
                others = [i for i in selected if i != q and kinds[i] != "rest"]
                quality_alone = _tss_range([week[q]])[1]
                if others and quality_alone <= tss_cap:
                    i = others[-1]
                    kinds[i], budgets[i] = "rest", 0
                    reasons.append("session_count_reduced_for_fixed_quality_load")
                else:
                    kinds[q] = "easy" if budgets[q] >= 20 else "rest"
                    if kinds[q] == "rest":
                        budgets[q] = 0
                    reasons.append("quality_exceeds_recent_load_ceiling")
            else:
                active = [i for i in selected if kinds[i] != "rest"]
                if not active:
                    break
                i = active[-1]
                kinds[i], budgets[i] = "rest", 0
        week = make_week()
    if load_limited:
        reasons.append("recent_load_ceiling")
    return week, reasons


def recommend(analysis, ftp=None, as_of=None, goal=None, protocol=None, coaching=None):
    day = date.fromisoformat(as_of or analysis["as_of"])
    ftp = _num(ftp if ftp is not None else analysis.get("ftp_w"))
    if ftp is not None and ftp <= 0:
        raise ValueError("ftp must be positive or null")
    goal = validate_goal({k: v for k, v in (goal or {}).items() if k not in ("id", "set_on")})
    choice = resolve(goal, protocol, day.isoformat())
    coaching = {**(analysis.get("training_response") or {}), **(coaching or {})}
    flags = analysis.get("caution_flags", [])
    fresh = analysis.get("data_age_days", 0) == 0 and analysis.get("as_of") == day.isoformat()
    active_flags = flags if fresh else []
    subjective = analysis.get("subjective_recovery") or {}
    if subjective.get("date") == day.isoformat() and subjective.get("status") == "caution":
        active_flags = active_flags+["athlete_reported_recovery_concern"]
    history = analysis.get("training_history") or {}
    assessment = assess_quality(analysis, day, ftp, choice["protocol"])
    recovery = assessment["recovery"]["decision"]
    target_dose = coaching.get("target")
    current_dose = coaching.get("current_target") or target_dose
    confirmed_context = bool(target_dose and coaching.get("decision") in ("progress","repeat","regress")
                             and choice["protocol"] in ("auto",target_dose["protocol"])
                             and ftp and recovery["quality_policy"] not in ("pause_until_review","insufficient_current")
                             and "confirmed_rest_reentry" not in assessment["blocked_reasons"])
    if confirmed_context:
        selected_target=target_dose
        if coaching["decision"]=="progress" and not recovery["allow_progression"]:
            selected_target=current_dose
            assessment["notes"].append("progression_deferred_preserve_confirmed_dose")
        base,level=selected_target["dose"],selected_target["progression_level"]
        if selected_target.get("prescription"):
            candidates=[{"protocol":selected_target["protocol"],"dose":base+(f"+{level}" if level else ""),
                         "prescription":deepcopy(selected_target["prescription"])}]
            if selected_target != current_dose and current_dose.get("prescription"):
                candidates.append({"protocol":current_dose["protocol"],"dose":current_dose["dose"]+
                    (f"+{current_dose['progression_level']}" if current_dose["progression_level"] else ""),
                    "prescription":deepcopy(current_dose["prescription"])})
        else:
            candidates=[{"protocol":selected_target["protocol"],"dose":base+(f"+{i}" if i else "")}
                        for i in range(level,-1,-1)]
            if base=="standard":
                candidates.append({"protocol":selected_target["protocol"],"dose":"entry"})
        assessment["initial_candidates"]=assessment["candidates"]
        assessment["initial_blocked_reasons"]=assessment["blocked_reasons"]
        assessment["blocked_reasons"]=[]
        assessment["candidates"]=candidates
        assessment["notes"].append("confirmed_prescription_response_precedes_initial_template")
    assessment["maximum_work_fraction"] = None if confirmed_context else WORK_FRACTION_CAP
    if coaching.get("allow_quality") is False:
        assessment["candidates"] = []
        assessment["notes"].append("weekly_quality_already_done_or_not_remaining")
    if coaching.get("decision") == "hold" and coaching.get("reason") in ("recovery_or_symptom_concern", "entry_dose_not_tolerated"):
        if coaching.get("concern_type") == "symptoms":
            assessment["candidates"] = []
            assessment["blocked_reasons"].append("unresolved_reported_symptoms")
        elif assessment["candidates"]:
            assessment["candidates"] = [{"protocol":"sweet_spot", "dose":"entry"}]
            assessment["notes"].append("previous_difficulty_requires_recheck_not_weekly_deload")
            recovery["quality_delay_days"] = max(1, recovery["quality_delay_days"])
            recovery["allow_progression"] = False
    reasons = assessment["blocked_reasons"] + assessment["notes"]
    if active_flags:
        reasons.append("caution_flag")
    budget_cap, tss_cap, cap_basis, volume = _volume_reference(history, day, goal,
        coaching if confirmed_context and recovery["allow_progression"] and coaching.get("supporting_sessions") else None)
    unadjusted_cap = budget_cap
    unadjusted_tss = tss_cap
    reduction = {"applied": recovery["weekly_factor"] < 1, "factor": recovery["weekly_factor"],
                 "reason": recovery["weekly_reduction_reason"], "state": recovery["state"],
                 "scope": "remaining_week" if "remaining_minutes" in coaching else "next_seven_days",
                 "reassess_on": recovery["reassess_on"],
                 "current_flags": active_flags, "stale_flags": flags if not fresh else [],
                 "unadjusted_weekly_minutes_cap": unadjusted_cap,
                 "unadjusted_weekly_tss_proxy_cap": unadjusted_tss}
    if volume["coverage"] == "incomplete":
        reasons.append("response_supported_growth_with_incomplete_recording" if volume["growth_applied_pct"] else "recording_incomplete_no_automatic_growth")
    if volume["coverage"] == "incomplete" and volume["latest_observed_age_days"] > 7:
        reasons.append("recent_training_unconfirmed")
    if cap_basis == "confirmed_rest_reentry":
        reasons.append("confirmed_rest_reentry")
    target = int(goal["weekly_hours"]*60) if goal.get("weekly_hours") is not None else budget_cap
    budget = min(target, budget_cap)
    familiar_max = volume["longest_observed_session_minutes"]
    max_session = goal.get("max_session_minutes", int(familiar_max) if familiar_max is not None else 150)
    if familiar_max is not None:
        max_session = min(max_session, int(familiar_max))
    if cap_basis in ("no_measured_history_starter", "confirmed_rest_reentry"):
        max_session = min(max_session, 30)
    dates = [day+timedelta(days=i+1) for i in range(7)]
    availability = goal.get("availability")
    caps = [min(max_session, availability.get(str(d.isoweekday()), 0) if availability is not None else max_session)
            for d in dates]
    if recovery["session_action"] == "rest_and_review":
        caps[0] = 0
    if coaching.get("window_end"):
        caps = [cap if d.isoformat() <= coaching["window_end"] and d.isoformat() not in coaching.get("blocked_dates", []) else 0
                for d, cap in zip(dates, caps)]
    if "remaining_minutes" in coaching:
        budget = min(max(0, int(budget-coaching.get("spent_minutes", 0)-coaching.get("reserved_minutes", 0))), int(coaching["remaining_minutes"]))
        # Keep the existing week's cap, deduct actual work, and never catch up missed sessions.
        previous_remaining = coaching.get("remaining_tss")
        if previous_remaining is None or coaching.get("spent_tss") is None:
            tss_cap = None
        else:
            tss_cap = min(previous_remaining, max(0, tss_cap-coaching["spent_tss"]-coaching.get("reserved_tss", 0))) if tss_cap is not None else previous_remaining
    reduction["unadjusted_allocation_minutes"] = budget
    budget = int(budget*recovery["weekly_factor"])
    budget_cap = budget if "remaining_minutes" in coaching else int(budget_cap*recovery["weekly_factor"])
    if tss_cap is not None:
        tss_cap *= recovery["weekly_factor"]
    requested_sessions = min(goal.get("weekly_sessions", 3), coaching.get("remaining_sessions", 7))
    recent_hard = [date.fromisoformat(d) for d in assessment["recent_challenging_dates"]]
    fixed = Reservations(analysis.get("icu_calendar"),dates,ftp,coaching.get("window_end"))
    if fixed.today_hard and day not in recent_hard:
        recent_hard.append(day)
    total_sessions = requested_sessions
    allocation_cap = tss_cap
    if fixed.indices:
        budget,requested_sessions,tss_cap = fixed.reserve(dates,caps,budget,requested_sessions,tss_cap)
        reasons.extend(fixed.issues)
        if fixed.quality or fixed.uncertain:
            assessment["candidates"] = []
            assessment["blocked_reasons"].append("icu_quality_already_scheduled" if fixed.quality else "icu_intensity_unresolved")
    attempts, chosen, week, allocation_reasons = [], None, None, []
    for candidate in assessment["candidates"]:
        kind = PROTOCOLS[candidate["protocol"]]["kind"]
        trial, constraints = _schedule(ftp, dates, caps, budget, requested_sessions,
            recent_hard, kind, candidate["dose"], volume["repeated_long_session_minutes"], tss_cap, False,
            recovery["quality_delay_days"], prescription=candidate.get("prescription"), occupied=fixed.indices)
        work = sum(s["duration_minutes"] for w in trial for s in w["steps"] if s["label"] == "effort")
        total = sum(w["duration_minutes"] for w in trial) + fixed.minutes
        if work and (confirmed_context or work <= total*WORK_FRACTION_CAP):
            chosen, week, allocation_reasons = candidate, trial, constraints
            break
        attempts.append({"protocol":candidate["protocol"], "dose":candidate["dose"],
                         "reasons":constraints + (["initial_quality_work_share_limit"] if work else ["quality_does_not_fit"])})
    if chosen is None:
        week, allocation_reasons = _schedule(ftp, dates, caps, budget, requested_sessions,
            recent_hard, None, "standard", volume["repeated_long_session_minutes"], tss_cap,
            recovery["quality_policy"] == "pause_until_review" or cap_basis in ("no_measured_history_starter", "confirmed_rest_reentry"),
            recovery["quality_delay_days"], occupied=fixed.indices)
    selected_protocol = chosen["protocol"] if chosen else "conservative"
    selected_dose = chosen["dose"] if chosen else None
    selected_level = int(selected_dose.split("+")[1]) if selected_dose and "+" in selected_dose else 0
    selected_base = selected_dose.split("+")[0] if selected_dose else None
    assessment.update(selected_protocol=selected_protocol, selected_dose=selected_base, progression_level=selected_level,
                      requires_session_day_recheck=bool(chosen),
                      fit_attempts=attempts, status="not_requested" if choice["protocol"] == "conservative"
                      else "withheld" if chosen is None else "adapted" if attempts or selected_base == "entry" and not confirmed_context
                      or choice["protocol"] not in ("auto", selected_protocol) else "planned")
    if fixed.quality:
        assessment.update(status="already_scheduled",requires_session_day_recheck=True)
    if attempts:
        reasons.append("quality_dose_reduced_to_fit_constraints" if chosen else "quality_time_load_or_distribution_limit")
    reasons.extend(allocation_reasons)
    if target > budget_cap:
        reasons.append("starter_volume_limit" if cap_basis == "no_measured_history_starter"
                       else "observed_volume_reference" if volume["coverage"] == "incomplete"
                       else "recent_volume_ceiling")
    if availability is None:
        reasons.append("availability_not_configured")
    planned, sessions = sum(w["duration_minutes"] for w in week), sum(w["kind"] != "rest" for w in week)
    added_load = _tss_range(week)
    load_range = ([round(added_load[i]+fixed.load[i],2) for i in (0,1)]
                  if ftp and not fixed.unknown_load else None)
    if fixed.indices:
        fixed.summary.update(added_sessions=sessions, added_minutes=planned,
                             added_load_range=[round(v,2) for v in added_load] if ftp else None)
        planned += fixed.minutes
        sessions += len(fixed.events)
    model = analysis.get("load_model") or {}
    model_day = model.get("date")
    form = round(model["atl"]-model["ctl"], 1) if _num(model.get("atl")) is not None and _num(model.get("ctl")) is not None else None
    model_age = (day-date.fromisoformat(model_day)).days if model_day else None
    work_minutes = sum(s["duration_minutes"] for w in week for s in w["steps"] if s["label"] == "effort")
    low_minutes = sum(s["duration_minutes"] for w in week for s in w["steps"] if s["ftp_fraction"][1] <= .75)
    work_minutes += fixed.work
    low_minutes += fixed.low
    quality_changed = assessment["status"] in ("withheld", "adapted")
    quality_reasons = assessment["blocked_reasons"] + assessment["notes"]
    if attempts:
        quality_reasons.append("quality_dose_reduced_to_fit_constraints" if chosen else "quality_time_load_or_distribution_limit")
    if chosen:
        for w in week:
            if w["kind"] in QUALITY:
                w["session_day_recheck"] = assessment["session_day_recheck"]
    if recovery["quality_policy"] == "pause_until_review":
        for w in week:
            if w["kind"] != "rest":
                w["session_day_recheck"] = "Provisional easy session only: reassess current symptoms and recovery before riding; the next review can restore future work without catching up."
    intensity = {"work_minutes": work_minutes, "low_intensity_minutes": low_minutes,
                 "other_minutes": planned-work_minutes-low_minutes,
                 "work_fraction": round(work_minutes/planned, 4) if planned else 0,
                 "quality_sessions": fixed.quality + sum(w["kind"] in QUALITY for w in week),
                 "maximum_work_fraction": None if confirmed_context else WORK_FRACTION_CAP,
                 "dose_basis": "confirmed_completion_and_response" if confirmed_context else "initial_history_based_trial",
                 "basis": "Prescribed work bouts versus support minutes; not physiological time-in-zones or an 80/20 claim."}
    focus = {"sweet_spot": "用可重复完成的亚阈值工作段发展持续输出，同时保留低强度耐力训练。",
             "threshold": "用可控制的阈值工作段发展持续输出，依据完成情况和随后恢复再进阶。",
             "short_intervals": "用较短的近阈值工作段练习重复输出，依据完成情况和随后恢复再延长。",
             "conservative": "以可持续完成的低强度骑行为功率发展建立基础，再依据训练与恢复证据复核质量课。"}[selected_protocol]
    if recovery["quality_policy"] == "pause_until_review":
        focus = "先处理当前恢复问题，再复核质量课；恢复训练仍服务于长期功率发展。"
    elif selected_protocol == "conservative" and choice["protocol"] == "conservative":
        focus = "按已选择的低强度偏好安排耐力训练，保留长期功率发展方向。"
    if fixed.quality and recovery["quality_policy"] != "pause_until_review":
        focus = "已有 ICU 质量课计入本周强度安排，剩余训练以低强度骑行为主。"
    if fixed.indices:
        week = fixed.merge(week)
    applied_target = {"protocol":selected_protocol,"dose":selected_base,"progression_level":selected_level} if chosen else None
    if chosen and chosen.get("prescription"):
        applied_target["prescription"] = chosen["prescription"]
    progression_applied = bool(coaching.get("decision")=="progress" and recovery["allow_progression"]
                               and applied_target==target_dose)
    progression_reasons = []
    if target_dose and applied_target!=target_dose:
        if choice["protocol"] not in ("auto",target_dose["protocol"]):
            progression_reasons.append("user_protocol_preference")
        if coaching.get("allow_quality") is False:
            progression_reasons.append("weekly_quality_already_done_or_not_remaining")
        if not recovery["allow_progression"]: progression_reasons.append("current_recovery_calls_for_maintenance")
        progression_reasons.extend(reason for attempt in attempts for reason in attempt["reasons"])
        if not chosen: progression_reasons.extend(assessment["blocked_reasons"])
    applied_decision = ("progress" if progression_applied else
                        "repeat" if applied_target==current_dose else
                        "regress" if coaching.get("decision")=="regress" and applied_target==target_dose else
                        "adjust_to_constraints" if chosen else "withheld") if target_dose else None
    protocol_description = protocol_summary(selected_protocol, selected_base, selected_level)
    if chosen and chosen.get("prescription"):
        efforts = [s for s in chosen["prescription"]["steps"] if s["label"]=="effort"]
        durations = [s["duration_minutes"] for s in efforts]
        shape = f"{len(efforts)}×{durations[0]:g}" if len(set(durations))==1 else "+".join(f"{m:g}" for m in durations)
        protocol_description["description"] = "沿用已完成课程结构："+shape+" 分钟工作段，采用记录的绝对功率。"
    return {"state": "proposed", "requires_confirmation": True, "execution_supported": False,
            "rule_version": VERSION, "protocol": protocol_description,
            "protocol_basis": {**choice, "requested_protocol":choice["protocol"], "protocol":selected_protocol,
                               "selection_basis":"training_and_recovery_evidence" if choice["protocol"] != "conservative" else "user_preference"},
            "training_objective": training_objective(goal, ftp, analysis.get("power_to_weight")),
            "training_focus": focus,
            "goal": goal, "sessions": sessions, "planned_minutes": planned, "weekly_target_minutes": target,
            "unmet_target_minutes": max(0, target-planned), "unmet_sessions": max(0, total_sessions-sessions),
            "downgraded_reason": ";".join(dict.fromkeys(quality_reasons or ["entry_dose"])) if quality_changed else None,
            "constraint_reasons": list(dict.fromkeys(reasons)),
            "quality_assessment": assessment, "planned_intensity": intensity, "recovery_assessment": recovery,
            "coaching_adjustment": {**coaching, "applied_progression_level": selected_level,
                                    "applied_target":applied_target,"applied_decision":applied_decision,
                                    "progression_applied":progression_applied,
                                    "not_applied_reasons":list(dict.fromkeys(progression_reasons))},
            "planning_limits": {"weekly_minutes_cap": budget_cap, "cap_basis": cap_basis,
                                "cap_is_capacity_assessment": False,
                                "availability_basis": "saved_preferences" if availability is not None else "assumed_all_weekdays",
                                "availability_confirmed": availability is not None,
                                "weekly_increase_pct": volume["growth_applied_pct"],
                                "requested_weekly_increase_pct": goal.get("max_weekly_increase_pct", 10),
                                "volume_evidence": volume, "recovery_adjustment": reduction,
                                "single_session_minutes_cap": max_session,
                                "weekly_tss_proxy_cap": round(allocation_cap, 2) if allocation_cap is not None else None,
                                "availability_minutes": {d.isoformat(): caps[i] for i, d in enumerate(dates)},
                                "quality_evidence": {"recovery": assessment["recovery"], "history": assessment["history"],
                                                     "maximum_work_fraction": assessment["maximum_work_fraction"]},
                                "heuristics": "10% default growth only with complete history; otherwise the largest observed seven-day dose within 14 days (28 if none recent), without growth. Repeated long rides shape one long session. A 30-minute/session starter (at most 90/week) applies only without measured history or after confirmed rest. These, the 20-minute session minimum, multi-day recovery decisions and quality gates are product heuristics, not validated safety cutoffs."},
            "planned_tss_proxy_range": load_range,
            "fueling": fueling.for_week(week,analysis.get("coach_guidance")),
            **({"calendar_commitments":fixed.summary} if fixed.indices else {}),
            "availability_confirmed":availability is not None,
            "quality_work_minutes": work_minutes,
            "next_workout": week[0], "week_plan": [w for w in week if not coaching.get("window_end") or w["date"] <= coaching["window_end"]],
            "rationale": {"caution_flags": flags, "incomplete_data": bool(assessment["blocked_reasons"] or assessment["notes"]),
                          "training_history": history, "recent_activity_context": analysis.get("activities", []),
                          "load_model": model, "load_form": form, "load_model_age_days": model_age,
                          "load_model_used_for_prescription": False,
                          "approach": "Develop sustainable power using recorded training, completed doses and recovery; individual targets describe direction, not prescribed capacity. CTL/ATL are context only. Reassess every day."},
            "questions": ["Any unusual symptoms or soreness?", "How hard did the last ride feel (RPE 1–10)?"],
            "limitations": ["Local draft only; no calendar write or automatic FTP change.",
                            "Only recorded indoor cycling informs volume and load; other sport and daily stress need separate review.",
                            "Targets are ceilings, not obligations. Incomplete recording limits confidence and automatic growth; it is not evidence of fatigue or a rest week.",
                            "Observed volume is a lower bound on recorded training, not measured capacity or proof of recovery. Older references require current training confirmation.",
                            "Prescribed power-based TSS range is a proxy, not actual workout TSS or an injury-risk prediction.",
                            "No optimal periodisation, readiness score or causal claim is inferred from dates, HRV or correlations."]}
