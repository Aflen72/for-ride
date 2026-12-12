"""Descriptive metrics with explicit time, coverage and comparability limits."""
from __future__ import annotations

import math
from datetime import date, timedelta
from statistics import mean, pstdev

MIN_SAMPLES = 10
VERSION = "relationships-4"


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def pearson(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys)
             if _num(x) is not None and _num(y) is not None]
    if len(pairs) < 3:
        return None
    mx, my = mean(x for x, _ in pairs), mean(y for _, y in pairs)
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    syy = sum((y - my) ** 2 for _, y in pairs)
    if not sxx or not syy:
        return None
    return max(-1.0, min(1.0, sum((x-mx)*(y-my) for x, y in pairs) / math.sqrt(sxx*syy)))


def decoupling(stream, *, min_duration_s=1200, trim_start_s=600,
               trim_end_s=300, max_gap_s=30, threshold_pct=5.0, ftp=None):
    """Time-weighted mean-power/HR ratio; NOT TrainingPeaks' NP-based Pw:HR.

    Use left samples over their actual elapsed intervals. Missing/zero values and
    gaps stay in the denominator of coverage, never compress the time axis.
    Trimming and eligibility cutoffs are disclosed product heuristics.
    """
    time, power, hr = (stream.get(k) or [] for k in ("time", "watts", "heartrate"))
    if not time or not power or not hr:
        return {"status": "missing_stream"}
    if len(time) != len(power) or len(time) != len(hr):
        return {"status": "invalid_stream", "reason": "unaligned_arrays"}
    if any(_num(t) is None for t in time) or any(b <= a for a, b in zip(time, time[1:])):
        return {"status": "invalid_stream", "reason": "non_increasing_time"}
    start, end = time[0] + trim_start_s, time[-1] - trim_end_s
    duration = end - start
    base = {"method": "elapsed_weighted_mean_power_hr_ratio", "duration_s": max(0, duration),
            "window_s": [start, end], "trim_start_s": trim_start_s, "trim_end_s": trim_end_s,
            "required_duration_s": min_duration_s, "max_gap_s": max_gap_s,
            "eligibility_heuristics": {"minimum_half_coverage": 0.9, "maximum_power_cv": 0.15,
                                       "maximum_half_power_change_pct": 5, "maximum_power_ftp": 0.8}}
    if duration < min_duration_s:
        return {**base, "status": "insufficient_duration"}
    midpoint = (start + end) / 2
    sums = [[0.0] * 4 for _ in range(2)]  # seconds, power*time, HR*time, power²*time
    for i, (a, b) in enumerate(zip(time, time[1:])):
        p, h = _num(power[i]), _num(hr[i])
        if p is None or h is None or p <= 0 or h <= 0 or b-a > max_gap_s:
            continue
        for half, (lo, hi) in enumerate(((start, midpoint), (midpoint, end))):
            seconds = max(0, min(b, hi) - max(a, lo))
            for j, v in enumerate((1, p, h, p*p)):
                sums[half][j] += seconds * v
    coverage = [v[0] / (duration/2) for v in sums]
    base["half_coverage"] = [round(v, 4) for v in coverage]
    if min(coverage) < 0.9:
        return {**base, "status": "insufficient_coverage"}
    (s1, p1, h1, q1), (s2, p2, h2, q2) = sums
    p1, h1, p2, h2 = p1/s1, h1/s1, p2/s2, h2/s2
    avg = (sums[0][1] + sums[1][1]) / (s1+s2)
    cv = math.sqrt(max(0, (q1+q2)/(s1+s2)-avg*avg)) / avg
    change = (p2-p1) / p1 * 100
    pct = (1 - (p2/h2)/(p1/h1)) * 100
    status = ("not_steady" if cv > 0.15 or abs(change) > 5
              else "unknown_intensity" if not ftp else
              "not_endurance" if avg/ftp > 0.8 else "ok")
    return {**base, "status": status,
            "first_half": {"avg_power_w": round(p1, 2), "avg_hr_bpm": round(h1, 2)},
            "second_half": {"avg_power_w": round(p2, 2), "avg_hr_bpm": round(h2, 2)},
            "power_cv": round(cv, 4), "power_change_pct": round(change, 2),
            "decoupling_pct": round(pct, 2), "threshold_pct": threshold_pct,
            "exceeds_threshold": pct >= threshold_pct if status == "ok" else None,
            "caveat": "Descriptive ratio only. Heat, hydration, sensor error and fatigue remain uncontrolled; 5% is not a fitness diagnosis."}


def hr_drift(stream, **kwargs):
    block = decoupling(stream, **kwargs)
    if "first_half" not in block:
        return block
    h1, h2 = block["first_half"]["avg_hr_bpm"], block["second_half"]["avg_hr_bpm"]
    return {**block, "drift_bpm": round(h2-h1, 2), "drift_pct": round((h2-h1)/h1*100, 2)}


def zone_distribution(activities, days=None, as_of=None):
    """Keep each saved HR-zone configuration separate; never infer LT1/LT2."""
    groups, skipped = {}, []
    for row in activities:
        if days is not None and as_of is not None and not _within(row.get("date"), as_of, days):
            continue
        times, bounds = row.get("hr_zone_time_s"), row.get("hr_zone_upper_bpm")
        if (not isinstance(times, list) or not isinstance(bounds, list)
                or not times or len(times) != len(bounds)
                or any(_num(t) is None or t < 0 for t in times)
                or any(_num(b) is None or b <= 0 for b in bounds)
                or any(b <= a for a, b in zip(bounds, bounds[1:])) or sum(times) <= 0):
            skipped.append(row.get("id"))
            continue
        key = tuple(bounds)
        group = groups.setdefault(key, {"upper_bpm": bounds, "seconds": [0.0]*len(times), "activities": 0})
        group["seconds"] = [a+b for a, b in zip(group["seconds"], times)]
        group["activities"] += 1
    for group in groups.values():
        total = sum(group["seconds"])
        group["shares_pct"] = [round(v/total*100, 1) for v in group["seconds"]]
        group["minutes"] = round(total/60, 1)
    return {"status": "ok" if groups else "no_zone_data", "groups": list(groups.values()),
            "activities": sum(g["activities"] for g in groups.values()), "skipped": skipped,
            "caveat": "Saved HR zones are descriptive; these boundaries do not establish physiological LT1/LT2 or polarized training."}


def _within(day, as_of, days):
    try:
        return 0 <= (date.fromisoformat(as_of)-date.fromisoformat(day)).days < days
    except (TypeError, ValueError):
        return False


def monotony_strain(tss_by_day, weeks=8, *, day_status=None, window_start=None, window_end=None):
    """Full ISO weeks only. Explicit zero is rest; absent/None is unknown.

    TSS-based descriptive analogue, not validation of Foster's session-RPE
    measure or of an injury/overtraining threshold.
    """
    if not tss_by_day:
        return {"status": "no_load_data", "weeks": []}
    end = date.fromisoformat(window_end) if window_end else max(date.fromisoformat(d) for d in tss_by_day)
    start = date.fromisoformat(window_start) if window_start else end-timedelta(days=weeks*7-1)
    buckets = {}
    for day, value in tss_by_day.items():
        parsed = date.fromisoformat(day)
        if not start <= parsed <= end:
            continue
        monday = parsed - timedelta(days=parsed.weekday())
        buckets.setdefault(monday, {})[parsed] = _num(value)
    rows = []
    for monday, entries in sorted(buckets.items()):
        whole_week = [monday+timedelta(days=i) for i in range(7)]
        dates = [d for d in whole_week if start <= d <= end]
        outside = [d.isoformat() for d in whole_week if not start <= d <= end]
        unavailable = {d.isoformat(): (day_status or {}).get(d.isoformat()) for d in dates
                       if (entries.get(d) is None or entries[d] < 0)
                       and (day_status or {}).get(d.isoformat()) in ("ftp_missing", "power_missing")}
        missing = [d.isoformat() for d in dates if (entries.get(d) is None or entries[d] < 0)
                   and d.isoformat() not in unavailable]
        iso = monday.isocalendar()
        row = {"week": f"{iso.year}-W{iso.week:02d}", "days": len(dates)-len(missing)-len(unavailable),
               "evaluated_days": len(dates), "outside_window_days": outside,
               "missing_days": missing, "load_unavailable_days": unavailable}
        if outside:
            rows.append({**row, "status": "partial_window"})
            continue
        if missing or unavailable:
            rows.append({**row, "status": "incomplete_week"})
            continue
        daily = [entries[d] for d in dates]
        deviation, total = pstdev(daily), sum(daily)
        if deviation == 0:
            rows.append({**row, "status": "zero_load" if total == 0 else "undefined_variance",
                         "load": round(total, 2), "monotony": None, "strain": None})
        else:
            value = mean(daily)/deviation
            rows.append({**row, "status": "ok", "load": round(total, 2),
                         "monotony": round(value, 3), "strain": round(total*value, 2)})
    return {"status": "ok" if any(r["status"] == "ok" for r in rows) else "insufficient_weeks",
             "weeks": rows, "window": {"start": start.isoformat(), "end": end.isoformat()},
            "load_measure": "estimated_indoor_cycling_TSS",
            "caveat": "Complete seven-day records required. Partial boundary weeks are not missing training; TSS-based analogue, no risk cutoff or zero-filling."}


def lag_correlation(x_by_day, y_by_day, lag_days=1, min_pairs=MIN_SAMPLES, *, start=None, end=None):
    pairs = []
    for day, value in sorted(x_by_day.items()):
        target = (date.fromisoformat(day)+timedelta(days=lag_days)).isoformat()
        if start and (day < start or target < start) or end and (day > end or target > end):
            continue
        x, y = _num(value), _num(y_by_day.get(target))
        if x is not None and y is not None:
            pairs.append((day, target, x, y))
    block = {"pairs": len(pairs), "required": min_pairs, "lag_days": lag_days,
             "paired_dates": [{"x": p[0], "y": p[1]} for p in pairs]}
    if len(pairs) < min_pairs:
        return {**block, "status": "insufficient_pairs"}
    r = pearson([p[2] for p in pairs], [p[3] for p in pairs])
    if r is None:
        return {**block, "status": "undefined_variance"}
    return {**block, "status": "ok", "r": round(r, 3),
            "caveat": "Exploratory association, not causation. Serial dependence, missingness, multiple comparisons and confounding preclude significance or readiness claims."}


def efficiency_trend(activities):
    """Report individual NP/HR values, without a mixed-workout adaptation trend."""
    points = []
    for row in activities:
        power, hr = _num(row.get("normalized_power_w")), _num(row.get("avg_hr_bpm"))
        if power and hr and power > 0 and hr > 0:
            points.append({"id": row.get("id"), "date": row["date"], "np_hr_ratio": round(power/hr, 3)})
    return {"status": "descriptive_only" if points else "insufficient_sessions",
            "sessions": len(points), "points": sorted(points, key=lambda p: (p["date"], str(p["id"]))),
            "caveat": "Whole-ride NP/HR mixes durations and intensities; no slope or fitness-change percentage is inferred without comparable steady endurance efforts."}
