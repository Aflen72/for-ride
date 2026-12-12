"""Indoor activity ledger. Only confirmed links carry prescribed workout credit."""
from bisect import bisect_right
from datetime import date, timedelta
from statistics import median

from . import course_history, feedback, icu_calendar
from .metrics import _num


def sustained(stream):
    """Maximum mean W over continuous elapsed windows, without filling dropouts."""
    if not stream or stream.get("sampling") != "native":
        return {}
    raw = stream.get("streams") or {}
    t, w = raw.get("time") or [], raw.get("watts") or []
    if len(t) < 2 or len(w) != len(t) or any(_num(x) is None for x in t):
        return {}
    energy, bad = [0.], [0.]
    for a, b, value in zip(t, t[1:], w):
        if b <= a:
            return {}
        ok = b-a <= 10 and _num(value) is not None and 0 <= value <= 2500
        energy.append(energy[-1]+((b-a)*value if ok else 0))
        bad.append(bad[-1]+(0 if ok else b-a))

    def at(prefix, x):
        i = bisect_right(t, x)-1
        if t[i] == x:
            return prefix[i]
        return prefix[i]+(prefix[i+1]-prefix[i])*(x-t[i])/(t[i+1]-t[i])

    result = {}
    for minutes in (5, 10, 20, 30, 60):
        sec = 60*minutes
        if t[-1]-t[0] < sec:
            continue
        # For a step signal a maximum starts or ends on a sample boundary.
        best = None
        for i, x in enumerate(t):
            if x+sec <= t[-1] and at(bad, x+sec) == bad[i]:
                best = max(best or 0, (at(energy, x+sec)-energy[i])/sec)
            if x-sec >= t[0] and at(bad, x-sec) == bad[i]:
                best = max(best or 0, (energy[i]-at(energy, x-sec))/sec)
        if best is not None:
            result[str(minutes)] = round(best, 1)
    return result


def _health(store, as_of):
    records = {}
    for row in store.wellness_provenance():
        if row["date"] > as_of:
            continue
        day = {}
        for field in ("sleep_hours", "hrv_ms", "resting_hr_bpm"):
            name = row.get("selected_sources", {}).get(field)
            sample = row.get("sources", {}).get(name) or {}
            method = sample.get("hrv_type") if field == "hrv_ms" else field
            if name and sample.get("device") and method and _num(sample.get(field)) is not None:
                day[field] = {"value":sample[field], "series":[name, sample["device"], method]}
        records[row["date"]] = day
    return records


def _changes(before, after):
    return {k:round(after[k]["value"]-v["value"], 2) for k, v in before.items()
            if k in after and after[k]["series"] == v["series"]}


def _comparisons(rows):
    comparisons = []
    for i, ride in enumerate(rows):
        # Compare like-duration rides from the same sport and recording source.
        # A similar duration is not evidence of identical terrain or intent.
        peers = [r for r in rows[:i] if r["date"] < ride["date"] and r["sport"] == ride["sport"]
                 and r["source"] == ride["source"] and r["source"]
                 and abs(r["duration_s"]/ride["duration_s"]-1) <= .2]
        for peer in peers:
            common = [m for m in ("60", "30", "20", "10", "5") if m in ride["best_w"] and m in peer["best_w"]]
            if ride.get("route_id") and peer.get("route_id") and ride["route_id"] != peer["route_id"]:
                continue
            if not common:
                continue
            watts = {m:round(ride["best_w"][m]-peer["best_w"][m], 1) for m in common}
            pair = {"date":ride["date"], "activity_id":ride["id"], "prior_date":peer["date"], "prior_id":peer["id"],
                    "basis":"same_sport_source_duration_20pct", "watts_change":watts,
                    "pre_ride_change":_changes(peer["wake"], ride["wake"])}
            if ride.get("route_id") and ride["route_id"] == peer.get("route_id"):
                pair["basis"] = "same_route_id"
            if (ride["avg_power_w"] and peer["avg_power_w"] and abs(ride["avg_power_w"]/peer["avg_power_w"]-1) <= .03
                    and ride["avg_hr_bpm"] and peer["avg_hr_bpm"]):
                pair["avg_hr_change_at_similar_mean_power"] = round(ride["avg_hr_bpm"]-peer["avg_hr_bpm"], 1)
            comparisons.append(pair)
    return comparisons


def build(store, as_of, courses, days=28):
    from .coaching import _all_sessions
    end = date.fromisoformat(as_of)
    first = (end-timedelta(days=days-1)).isoformat()
    health = _health(store, as_of)
    native = {s["id"]:s for s in store.records("activity_stream")}
    reports = feedback.latest(store, as_of)
    linked = {}
    calendar = icu_calendar._record(store) or {}
    for course in calendar.get("history_workouts", []) + (calendar.get("snapshot") or {}).get("workouts", []):
        if course["date"] <= as_of and course.get("paired_activity_id"):
            linked[course["paired_activity_id"]] = {"event_id":course["event_id"], "status":"paired"}
    for report in feedback.latest(store, as_of, "course_feedback").values():
        if report.get("activity_id"):
            linked[report["activity_id"]] = {**report, "status":"reported_"+report["outcome"]}
    for block in store.coach_blocks():
        for s in _all_sessions(block):
            if s.get("activity_id") and (s.get("reported_as_of") or "") <= as_of:
                linked[s["activity_id"]] = {**s, "session_id":s["id"],
                                                "status":"substituted" if s["status"]=="substituted" else "local_"+s["status"]}
    for report in courses["sessions"]:
        if (report.get("activity_id") and report["status"] != "duplicate_activity"
                and linked.get(report["activity_id"],{}).get("status")!="substituted"):
            linked[report["activity_id"]] = report
    rows = []
    for ident, a in course_history.eligible(store, as_of).items():
        if a["date"] < first:
            continue
        row = {k:a.get(k) for k in ("date","id","sport","source","duration_s","normalized_power_w",
                                      "avg_power_w","avg_hr_bpm","start_local","route_id")}
        link, reported = linked.get(ident, {}), reports.get(ident, {})
        following = (date.fromisoformat(a["date"])+timedelta(days=1)).isoformat()
        wake = health.get(a["date"], {})
        after = health.get(following, {})
        stream = native.get(ident)
        if (link.get("reported_as_of") or "") > reported.get("reported_as_of",""):
            reported = {}
        row.update(link={k:link[k] for k in ("session_id","event_id","status","kind") if k in link},
                   feedback={**course_history.activity_report(a), **link.get("feedback", {}), **reported.get("feedback", {})},
                   outcome=(reported["outcome"] if reported.get("outcome") in ("attempted","substituted")
                            else link.get("status","observed")),
                   wake=wake, next_wake=after, overnight_change=_changes(wake, after),
                   best_w=sustained(stream) if stream and stream.get("date",a["date"]) == a["date"] else {})
        if (link.get("status")=="local_completed" and row["outcome"]!="substituted"
                and stream and stream.get("date",a["date"])==a["date"]):
            from .execution import interval_execution
            row["local_execution"] = interval_execution({**link,"feedback":row["feedback"]}, a, stream)
        rows.append(row)
    rows.sort(key=lambda r:(r["date"],r.get("start_local") or "",r["id"]))
    comparisons = _comparisons(rows)
    durations = [r["duration_s"] for r in rows]
    threshold = max(3600, median(durations)*1.5) if rows else 3600
    long_rides = [{k:r[k] for k in ("id","date","duration_s","overnight_change","next_wake")} for r in rows
                  if r["duration_s"] >= threshold and r["overnight_change"]]
    start = (end-timedelta(days=6)).isoformat()
    recent = [r for r in rows if r["date"] >= start]
    return {"start":first,"end":as_of,"rides":rows,"comparisons":comparisons,"long_rides":long_rides,
            "long_ride_threshold_s":threshold,
            "last_7d":{"start":start, "end":as_of, "count":len(recent),
                       "known_minutes":round(sum(r["duration_s"] for r in recent)/60, 1)}}


def describe(history):
    if not history or not history["rides"]:
        return []
    rows = history["rides"]
    current = rows[-1]
    lines = []
    for row in rows:
        if row["date"] != current["date"] and row["outcome"] != "substituted":
            continue
        mins, secs = divmod(round(row["duration_s"]), 60)
        clock = " "+row["start_local"][11:16] if row.get("start_local") else ""
        note = f"{row['date']}{clock} 骑行 {mins} 分 {secs:02d} 秒"
        if row["normalized_power_w"] is not None:
            note += f"，NP {row['normalized_power_w']:g} W"
        if row["avg_hr_bpm"]:
            note += f"，平均心率 {row['avg_hr_bpm']:g} bpm"
        if row["outcome"] == "substituted":
            note += "，改骑替代路线"
        if row["feedback"].get("difficulty") == "too_hard":
            note += "，反馈原课难以坚持" if row["outcome"] == "substituted" else "，体感偏难"
        if row["feedback"].get("rpe") is not None:
            note += f"，RPE {row['feedback']['rpe']:g}"
        lines.append(note+"。")
    pairs = [p for p in history["comparisons"] if p["date"] == current["date"]]
    pair = max(pairs, key=lambda p:(p["basis"]=="same_route_id", max(map(int,p["watts_change"])), p["prior_date"]), default=None)
    if pair:
        minutes = max(pair["watts_change"], key=int)
        values = [r for r in rows if r["id"] in (pair["prior_id"],pair["activity_id"])]
        change = pair["pre_ride_change"]
        label = "同路线" if pair["basis"] == "same_route_id" else "相近时长"
        line = f"{label}骑行的最佳连续 {minutes} 分钟均功率，" + " → ".join(
            f"{r['date']} {r['best_w'][minutes]:g} W" for r in values)
        context = [(f"{name} {change[f]:+g} {unit}" if change[f] else name+"持平") for f,name,unit in
                   (("sleep_hours","睡眠","小时"),("hrv_ms","HRV","ms")) if f in change]
        if "avg_hr_change_at_similar_mean_power" in pair:
            context.append(f"全程平均心率 {pair['avg_hr_change_at_similar_mean_power']:+g} bpm")
        delta = pair["watts_change"][minutes]
        lines.append(line+f"（{delta:+g} W）。"+("后一次"+"，".join(context)+"。" if context else ""))
    if history["long_rides"]:
        ride = history["long_rides"][-1]
        delta = ride["overnight_change"]
        changes = [f"{name} {ride['next_wake'][k]['value']:g} {unit}（{delta[k]:+g}）" for k,name,unit in
                   (("sleep_hours","睡眠","小时"),("hrv_ms","HRV","ms"),("resting_hr_bpm","静息心率","bpm")) if k in delta]
        lines.append(f"{ride['date']} 长骑 {ride['duration_s']/60:.0f} 分钟，次晨数据及相对前一晨变化为"+"，".join(changes)+"。")
    return lines
