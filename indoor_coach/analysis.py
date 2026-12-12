"""Transparent, non-diagnostic indoor-training summaries and draft suggestions.

Thresholds are conservative product heuristics, NOT validated fatigue cutoffs.
There is deliberately no composite readiness score or automatic FTP estimation.
"""
from datetime import date, timedelta
import math
from statistics import mean
from .provenance import classify_source
from .planning import recommend
from .recovery import FIELDS as RECOVERY_FIELDS, signal, assess as assess_recovery

VERSION = "heuristics-0.5"
EVIDENCE = [
    {"topic": "HRV individual trends", "url": "https://doi.org/10.1249/MSS.0000000000000910", "limit": "Runner study; does not validate this app's thresholds or a seven-day multi-metric score."},
    {"topic": "Consumer sleep stages", "url": "https://pubmed.ncbi.nlm.nih.gov/33378539/", "limit": "Device-dependent accuracy; sleep stages are descriptive only."},
    {"topic": "Readiness scores", "url": "https://doi.org/10.1515/teb-2025-0001", "limit": "No universal validated weighting assumed."},
]
NUMERIC = ("sleep_hours", "hrv_ms", "resting_hr_bpm", "deep_sleep_pct", "light_sleep_pct")


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _provenance(record):
    """Declared value provenance, backfilled conservatively for legacy rows.

    A row without the field is only assumed measured when its source is not a
    hand-entered one; a MANUAL row with no declaration is treated as recalled.
    """
    value = record.get("value_provenance")
    if value in ("measured", "self_reported", "estimated"):
        return value
    return "self_reported" if str(record.get("source") or "").upper() == "MANUAL" else "measured"


def _bedtime(value):
    if not isinstance(value, str):
        return None
    try:
        h, m = map(int, value.split(":"))
        return h * 60 + m if 0 <= h < 24 and 0 <= m < 60 else None
    except (ValueError, TypeError):
        return None


def circular_bedtime(values):
    """Clock mean, never arithmetic average across midnight; None if undefined."""
    minutes = [v for v in (_bedtime(x) for x in values) if v is not None]
    if not minutes:
        return None
    s = mean(math.sin(v * math.tau / 1440) for v in minutes)
    c = mean(math.cos(v * math.tau / 1440) for v in minutes)
    if math.hypot(s, c) < 0.1:
        return None
    minute = round(math.atan2(s, c) % math.tau * 1440 / math.tau) % 1440
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _snapshot_identity(source, record, key):
    device = record.get("device")
    kind = record.get("hrv_type") if key == "hrv_ms" else key
    return (source, device, kind) if source and device and kind else None


def _measurement_identity(record, key, metadata):
    meta = metadata.get(record.get("date"), {})
    source = meta.get("selected_sources", {}).get(key)
    return _snapshot_identity(source, meta.get("sources", {}).get(source, {}), key)


def _reference(wellness, manual, as_of, today, window_days=7, provenance=()):
    start = as_of - timedelta(days=window_days)
    days = {}
    for row in wellness:
        d = _day(row.get("date"))
        if d and start <= d < as_of:
            days[d] = row  # One merged record per day, last supplied version wins.
    refs, warnings = {}, []
    metadata = {r["date"]: r for r in provenance}
    history = {_day(day): meta for day, meta in metadata.items()
               if _day(day) is not None and start <= _day(day) < as_of}

    def observations(key):
        identity = _measurement_identity(today, key, metadata)
        if metadata:
            # Manual priority selects today's displayed value, not which stored
            # historical snapshots exist. Match the field's own source and device.
            if identity is None:
                return {}, None
            source = identity[0]
            candidates = {day: meta.get("sources", {}).get(source, {})
                          for day, meta in history.items()}
            candidates = {day: row for day, row in candidates.items()
                          if _snapshot_identity(source, row, key) == identity}
        else:
            candidates = days
            if key == "hrv_ms":
                candidates = {day: row for day, row in candidates.items()
                              if today.get("device") and today.get("hrv_type")
                              and row.get("device") == today["device"]
                              and row.get("hrv_type") == today["hrv_type"]}
        valid = _bedtime if key == "bedtime" else _number
        return {day: row[key] for day, row in candidates.items()
                if valid(row.get(key)) is not None}, identity

    if manual:
        mstart, end = _day(manual.get("period_start")), _day(manual.get("period_end"))
        n = _number(manual.get("sample_count"))
        valid = mstart is not None and end is not None and as_of - timedelta(days=7) <= mstart <= end < as_of and n is not None and n.is_integer() and 1 <= n <= (end-mstart).days+1
        if not valid:
            warnings.append("Manual baseline ignored: require a valid prior-seven-day period and sample_count within that period.")
            manual = None
    for key in NUMERIC + ("bedtime",):
        values, identity = observations(key)
        refs[key] = {
            "mean": circular_bedtime(values.values()) if key == "bedtime"
                    else mean(_number(v) for v in values.values()) if values else None,
            "sample_count": len(values), "source": "daily_records",
            "selection_basis": "matched_source_snapshots" if metadata else "daily_records_without_provenance",
            "series": {"source": identity[0], "device": identity[1], "measurement_type": identity[2]} if identity else None,
            "sample_dates": [d.isoformat() for d in sorted(values)]}
        valid = _bedtime if key == "bedtime" else _number
        if manual and valid(manual.get(key)) is not None:
            compatible = key != "hrv_ms" or (today.get("device") and today.get("hrv_type")
                and manual.get("device") == today["device"] and manual.get("hrv_type") == today["hrv_type"])
            if compatible:
                refs[key] = {"mean": manual[key] if key == "bedtime" else _number(manual[key]),
                             "sample_count": int(manual["sample_count"]), "source": "manual_summary",
                             "selection_basis": "manual_summary",
                             "period_start": manual["period_start"], "period_end": manual["period_end"]}
        # Availability counts distinct dates across stored sources. It is not the
        # matched reference count and must not multiply days with several sources.
        available = {day for day, row in days.items() if valid(row.get(key)) is not None}
        available.update(day for day, meta in history.items()
                         if any(valid(row.get(key)) is not None for row in meta.get("sources", {}).values()))
        ref = refs[key]
        ref["history_sample_count"] = len(available)
        ref["comparison_status"] = ("current_missing" if valid(today.get(key)) is None else
                                    "no_comparable_history" if ref["mean"] is None else "comparable")
    return refs, warnings


def _recovery_trends(wellness, provenance, today, as_of):
    # Freeze a prior seven-day reference before the recent three-day window.
    # This avoids absorbing the possible fatigue episode into its own baseline.
    baseline, _ = _reference(wellness, None, as_of-timedelta(days=2), today, 7, provenance)
    recent, _ = _reference(wellness, None, as_of+timedelta(days=1), today, 3, provenance)
    metadata = {r["date"]: r for r in provenance}
    merged = {r["date"]: r for r in wellness}
    metrics = {}
    for key in RECOVERY_FIELDS:
        ref, observed = baseline[key], recent[key]
        rows = []
        for stamp in observed["sample_dates"]:
            series = observed["series"]
            row = metadata[stamp]["sources"][series["source"]] if series else merged[stamp]
            value = _number(row.get(key))
            rows.append({"date": stamp, "value": value,
                         "adverse": signal(key, value, ref["mean"]) if ref["sample_count"] >= 3 else None})
        metrics[key] = {"series": observed["series"], "baseline": ref, "observations": rows,
                        "missing_dates": [(as_of-timedelta(days=i)).isoformat() for i in (2,1,0)
                                          if (as_of-timedelta(days=i)).isoformat() not in observed["sample_dates"]]}
    return {"as_of": as_of.isoformat(), "window_start": (as_of-timedelta(days=2)).isoformat(),
            "baseline_start": (as_of-timedelta(days=9)).isoformat(),
            "baseline_end": (as_of-timedelta(days=3)).isoformat(), "metrics": metrics,
            "basis": "Same current source/device/type snapshots. Recent three calendar days versus the preceding seven, excluding the observation window; missing days are not normal values."}


def analyze(activities, wellness, baseline=None, as_of=None, ftp=None, window_days=7, load_as_of=None, provenance=()):
    as_date = _day(as_of)
    if as_date is None:
        raise ValueError("as_of must be an ISO date")
    # Wellness and activities age independently: a stale sleep row must not hide
    # training that was already recorded, so load is anchored to the requested day
    # while recovery dimensions stay on the newest day that actually has health data.
    load_date = _day(load_as_of) or as_date
    if type(window_days) is not int or not 3 <= window_days <= 90:
        raise ValueError("window_days must be 3..90")
    ftp = _number(ftp)
    if ftp is not None and ftp <= 0:
        raise ValueError("ftp must be positive or null")
    today = next((r for r in reversed(wellness) if _day(r.get("date")) == as_date), {})
    refs, warnings = _reference(wellness, baseline, as_date, today, window_days, provenance)
    dimensions = {}
    metadata = {r["date"]: r for r in provenance}
    for key in NUMERIC + ("bedtime",):
        current = today.get(key) if key == "bedtime" else _number(today.get(key))
        if key == "bedtime" and _bedtime(current) is None:
            current = None
        ref = refs[key]
        status, delta = "insufficient_data", None
        if current is not None and ref["mean"] is not None:
            delta = ((_bedtime(current) - _bedtime(ref["mean"]) + 720) % 1440 - 720) if key == "bedtime" else current - ref["mean"]
            status = "descriptive_only" if key in ("deep_sleep_pct", "light_sleep_pct") else "no_heuristic_flag"
            if ref["sample_count"] < 3:
                status = "limited_reference"
            elif ((key == "sleep_hours" and delta <= -1) or (key == "resting_hr_bpm" and delta >= 7) or (key == "bedtime" and delta >= 90) or (key == "hrv_ms" and ref["mean"] > 0 and current / ref["mean"] <= 0.8)):
                # Bedtime is one-sided on purpose: falling asleep much *earlier* than
                # usual is not a recovery risk, while drifting later is.
                status = "caution"
        valid = _bedtime if key == "bedtime" else _number
        observed = [r for r in wellness if _day(r.get("date")) and _day(r["date"]) <= as_date
                    and valid(r.get(key)) is not None]
        latest = max(observed, key=lambda r: r["date"]) if observed else None
        identity = _measurement_identity(latest, key, metadata) if latest else None
        last_value = ({"date": latest["date"], "value": latest[key],
                       "age_days": (load_date-_day(latest["date"])).days,
                       "source": identity[0] if identity else None,
                       "device": identity[1] if identity else None,
                       "measurement_type": identity[2] if identity else None} if latest else None)
        dimensions[key] = {"current": current, "reference": ref, "delta": delta, "status": status,
                           "latest_observation": last_value}
    summaries, ignored, restricted, unknown, unknown_source = [], 0, 0, 0, 0
    seen = set()
    for i, a in enumerate(activities):
        d = _day(a.get("date"))
        if not d or not load_date - timedelta(days=6) <= d <= load_date:
            continue
        ident = str(a.get("id", f"row-{i}"))
        if ident in seen:
            continue
        seen.add(ident)
        source_status = classify_source(a)  # Recheck legacy/direct rows, not only connector output.
        if source_status == "restricted":
            restricted += 1
            continue
        if source_status == "unknown":
            unknown_source += 1
            continue
        if a.get("indoor") is not True:
            if a.get("indoor") is False:
                ignored += 1
            else:
                unknown += 1
            continue
        if str(a.get("sport", "")).lower() not in ("ride", "virtualride", "cycling", "indoorcycling", "indoor_cycling", "virtual_ride", "virtual cycling", "indoor cycling"):
            ignored += 1
            continue
        duration = _number(a.get("duration_s"))
        np = _number(a.get("normalized_power_w"))
        valid_load = duration is not None and duration > 0 and np is not None and np > 0 and ftp is not None
        intensity = np / ftp if valid_load else None
        summaries.append({"id": a.get("id"), "date": d.isoformat(), "duration_minutes": duration / 60 if duration is not None and duration >= 0 else None, "avg_power_w": _number(a.get("avg_power_w")), "normalized_power_w": np, "avg_hr_bpm": _number(a.get("avg_hr_bpm")), "intensity_factor": round(intensity, 3) if intensity is not None else None, "estimated_tss": round(duration / 3600 * intensity ** 2 * 100, 1) if valid_load else None, "value_provenance": _provenance(a), "source": a.get("source")})
        if a.get("heart_rate_quality") in ("missing_zero", "invalid"):
            summaries[-1]["heart_rate_quality"] = a["heart_rate_quality"]
    if restricted:
        warnings.append("Restricted activities exist: missing metrics are not zero load. Obtain an authorized original export if needed; do not bypass source restrictions.")
    if unknown_source:
        warnings.append("Activities with unverified source were excluded; missing load is unknown, not zero or confirmed Strava restriction.")
    if unknown:
        warnings.append("Some activities have unknown indoor status and were not counted.")
    estimates = sum(1 for a in summaries if a["value_provenance"] != "measured")
    if estimates:
        warnings.append("Some estimated TSS comes from self-reported or estimated power; it is counted but is not measured load.")
    flags = [k for k, v in dimensions.items() if v["status"] == "caution"]
    ref_start = (as_date - timedelta(days=window_days)).isoformat()
    ref_end = (as_date - timedelta(days=1)).isoformat()
    # A wide requested window is not a wide baseline: report the days that actually
    # carry data, otherwise "90 days" reads as 90 days of evidence.
    coverage_days = [d["reference"]["sample_count"] for d in dimensions.values() if d["reference"]["sample_count"]]
    effective_days = max(coverage_days) if coverage_days else 0
    if effective_days and effective_days < window_days:
        window_note = (f"{window_days} days is an initial personal reference, but only {effective_days} days have usable "
                       f"data; treat {effective_days} days as the effective baseline. Thresholds are unvalidated product heuristics.")
    else:
        window_note = f"{window_days} days is an initial personal reference, not a clinical baseline. Thresholds are unvalidated product heuristics."
    total = sum(a["estimated_tss"] for a in summaries if a["estimated_tss"] is not None)
    result = {"schema_version": "0.1", "as_of": as_date.isoformat(), "rule_version": VERSION, "ftp_w": ftp, "ftp_updated": False, "load_ftp_basis": "All estimated TSS uses the caller-supplied current FTP; not historical FTP or original platform TSS.", "reference_window": {"start": ref_start, "end": ref_end, "effective_days": effective_days}, "reference_window_days": window_days, "dimensions": dimensions, "caution_flags": flags, "activities": summaries, "load": {"known_minutes": round(sum(a["duration_minutes"] or 0 for a in summaries), 1), "estimated_tss_known_only": round(total, 1) if any(a["estimated_tss"] is not None for a in summaries) else None, "tss_complete": bool(summaries) and all(a["estimated_tss"] is not None for a in summaries) and not restricted and not unknown and not unknown_source, "restricted_count": restricted, "unknown_indoor_count": unknown, "unknown_source_count": unknown_source, "excluded_count": ignored, "self_reported_tss_count": estimates, "tss_includes_estimates": bool(estimates), "restricted_count_scope": "seven_day_load_window", "load_window": {"oldest": (load_date - timedelta(days=6)).isoformat(), "newest": load_date.isoformat()}}, "coverage": {"current_health_fields": sum(v["current"] is not None for v in dimensions.values()), "health_fields_total": len(dimensions), "indoor_activity_count": len(summaries)}, "warnings": warnings, "limitations": ["No composite readiness score; absence of a flag does not demonstrate recovery.", window_note, "TSS is an estimate from normalized power, duration and configured FTP; missing power is not inferred from speed or heart rate.", "Bedtime is local clock time; use a consistent timezone. Stage percentages are not used to prescribe intensity.", "Subjective recovery is recorded separately through record_checkin and record_training; it is not inferred from wearable metrics or converted into a composite readiness score.", "If unwell, dizzy, experiencing chest pain or unusual breathlessness, stop training and seek appropriate medical care."], "evidence": EVIDENCE}

    result["recovery_trends"] = _recovery_trends(wellness, provenance, today, as_date)
    result["recovery_assessment"] = assess_recovery(result, load_date)
    return result
