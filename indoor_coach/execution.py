"""Native elapsed-time execution grading shared by local and ICU prescriptions."""
import math
QUALITY = {"quality", "tempo", "threshold"}

def interval_execution(session, activity, stream, *, anchor_s=None, include_support=False):
    """Only grade time-aligned native data; missing alignment or gaps stay unknown."""
    if session["prescription"]["kind"] not in QUALITY:
        return {"status": "not_applicable", "blocks": []}
    anchor = session["feedback"].get("workout_start_s") if anchor_s is None else anchor_s
    if anchor is None:
        return {"status": "ungraded", "reason": "workout_start_not_confirmed", "blocks": []}
    if not stream or stream.get("sampling") != "native":
        return {"status": "ungraded", "reason": "native_power_stream_missing", "blocks": []}
    raw = stream.get("streams", {})
    heart = raw.get("heartrate") or []
    times, watts = raw.get("time", []), raw.get("watts", [])
    finite = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    if len(times) < 2 or len(times) != len(watts) or not all(finite(t) for t in times) or any(b <= a for a, b in zip(times, times[1:])):
        return {"status": "ungraded", "reason": "invalid_time_axis", "blocks": []}
    cursor, blocks = anchor, []
    for step in session["prescription"]["steps"]:
        end = cursor+step["duration_minutes"]*60
        if include_support or step["label"] == "effort":
            limits = step.get("power_w")
            if not limits:
                return {"status": "ungraded", "reason": "prescribed_power_missing", "blocks": []}
            hr_time = hr_sum = 0.
            covered = inside = weighted = above_lower = 0.
            for i, (a, b) in enumerate(zip(times, times[1:])):
                # Do not bridge dropouts or count a point past the recorded end.
                if b-a > 10 or not finite(watts[i]) or not 0 <= watts[i] <= 2500:
                    continue
                seconds = max(0, min(b, end)-max(a, cursor))
                if len(heart)==len(times) and finite(heart[i]) and 0 < heart[i] <= 250:
                    hr_time += seconds
                    hr_sum += seconds*heart[i]
                covered += seconds
                weighted += seconds*watts[i]
                if limits[0] <= watts[i] <= limits[1]:
                    inside += seconds
                if watts[i] >= limits[0]:
                    above_lower += seconds
            duration = end-cursor
            coverage = covered/duration
            in_range = inside/covered if covered else None
            blocks.append({"label": step["label"], "start_s": cursor, "end_s": end, "coverage": round(coverage, 4),
                           "mean_hr_bpm":round(hr_sum/hr_time,1) if hr_time >= .9*duration and hr_time>0 else None,
                           "mean_power_w": round(weighted/covered, 1) if covered else None,
                           "in_target_fraction": round(in_range, 4) if in_range is not None else None,
                           "at_or_above_lower_fraction": round(above_lower/covered,4) if covered else None,
                           "target_w": limits,
                           "status": "unknown" if coverage < .9 else "on_target" if in_range >= .8 else "off_target"})
        cursor = end
    status = "ungraded" if any(b["status"] == "unknown" for b in blocks) else "on_target" if blocks and all(b["status"] == "on_target" for b in blocks) else "off_target"
    return {"status": status, "blocks": blocks, "basis": "Confirmed elapsed-time anchor; prescribed absolute watts, not current FTP.",
            "heuristics": "At least 90% coverage and 80% covered seconds inside prescribed band. Gaps over 10 s withheld. Off-target is not a failure or its cause."}
