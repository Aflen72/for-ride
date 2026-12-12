"""Recovery decisions with separate daily, trend and remaining-week scope.

These explicit heuristics organize evidence; they do not diagnose fatigue,
illness, adaptation or an optimal deload. No composite readiness score.
"""
from datetime import timedelta

FIELDS = ("sleep_hours", "hrv_ms", "resting_hr_bpm")
DOMAIN = {"sleep_hours": "sleep", "hrv_ms": "autonomic", "resting_hr_bpm": "autonomic"}
VERSION = "recovery-3"


def signal(key, value, baseline):
    if value is None or baseline is None:
        return None
    return (value-baseline <= -1 if key == "sleep_hours" else
            value-baseline >= 7 if key == "resting_hr_bpm" else
            value/baseline <= .8 if baseline > 0 else None)


def assess(analysis, day):
    stamp = day.isoformat()
    fresh = analysis.get("as_of") == stamp and analysis.get("data_age_days", 0) == 0
    dimensions = analysis.get("dimensions", {})
    conflicts = {field for issue in analysis.get("data_review", {}).get("issues", [])
                 if issue["code"] == "source_conflicts" for row in issue["evidence"]
                 if row["date"] == stamp for field in row["fields"]}
    comparable = [key for key in FIELDS if fresh and key not in conflicts
                  and dimensions.get(key, {}).get("current") is not None
                  and dimensions[key].get("reference", {}).get("sample_count", 0) >= 3]
    trends = analysis.get("recovery_trends") or {}
    trends = trends.get("metrics", {}) if fresh and trends.get("as_of") == stamp else {}
    current, persistent, improving = [], [], []
    evidence = {}
    for key in FIELDS:
        trend = trends.get(key) or {}
        observations = trend.get("observations", [])
        flagged_dates = [o["date"] for o in observations if o.get("adverse") is True]
        now = next((o for o in observations if o["date"] == stamp), {})
        supported = key in comparable
        adverse = supported and (key in analysis.get("caution_flags", []) or now.get("adverse") is True)
        sustained = adverse and now.get("adverse") is True and len(flagged_dates) >= 2
        rhythm = analysis.get("sleep_rhythm") or {}
        if (key=="sleep_hours" and supported and rhythm.get("current")
                and rhythm.get("series",{}).get("device") and rhythm.get("as_of")==stamp):
            if rhythm["today_short"] or rhythm["persistent_short"]:
                adverse = True
                sustained = sustained or rhythm["persistent_short"]
                flagged_dates = sorted(set(flagged_dates + rhythm["recent_short_dates"] + [stamp]))
        if adverse:
            current.append(key)
        if sustained:
            persistent.append(key)
        if supported and not adverse and now.get("adverse") is False and any(d < stamp for d in flagged_dates):
            improving.append(key)
        evidence[key] = {"current_adverse": bool(adverse), "persistent": bool(sustained),
                         "recent_adverse_dates": flagged_dates, "trend": trend or None}
    subjective = analysis.get("subjective_recovery") or {}
    subjective = subjective if subjective.get("date") == stamp else {}
    reports = subjective.get("reports", [])
    symptoms = any(r.get("limiter") in ("illness", "pain") for r in reports)
    bad = subjective.get("status") == "caution"
    recovered = subjective.get("status") == "reported_recovered"
    history = [r for r in analysis.get("subjective_history", [])
               if (day-timedelta(days=2)).isoformat() <= r.get("date", "") <= stamp]
    bad_dates = sorted({r["date"] for r in history if r.get("status") == "caution"})
    if bad and stamp not in bad_dates:
        bad_dates.append(stamp)
    repeated_report = bad and len(bad_dates) >= 2
    domains = sorted({DOMAIN[k] for k in current})
    persistent_domains = sorted({DOMAIN[k] for k in persistent})
    state, reasons, factor, delay, quality, session = "no_current_concern", [], 1., 0, "normal", "follow_if_warmup_normal"
    if symptoms:
        state, reasons = "symptoms", ["current_illness_or_pain_report"]
        quality, session, delay = "pause_until_review", "rest_and_review", 1
    elif len(persistent_domains) >= 2 or repeated_report and persistent_domains:
        state, factor = "persistent_corroboration", .75
        reasons = ["persistent_independent_domains" if len(persistent_domains) >= 2 else "persistent_subjective_and_objective_signals"]
        quality, session, delay = "pause_until_review", "easy_or_rest", 1
    elif repeated_report or bad and persistent_domains:
        state, reasons, factor = "persistent_subjective", ["repeated_or_corroborated_unrecovered_report"], .85
        quality, session, delay = "pause_until_review", "easy_or_rest", 1
    elif bad or len(domains) >= 2 or persistent_domains:
        state, reasons = "acute_concern", (["current_unrecovered_report"] if bad else
                                         ["persistent_single_domain"] if persistent_domains else ["multiple_signals_today"])
        quality, session, delay = "entry_after_recheck", "easy_or_rest", 1
    elif current or fresh and "bedtime" in analysis.get("caution_flags", []):
        state, reasons = "isolated_signal", ["single_day_signal_without_persistent_corroboration"]
        quality, session = "maintain_after_recheck", "check_warmup"
    elif not comparable and not recovered:
        state, reasons = "insufficient_current", ["current_recovery_unavailable"]
        quality, session = "insufficient_current", "check_current_recovery"
    if improving:
        reasons.append("some_recent_signals_have_normalized")
    weekly_reason = reasons[0] if factor < 1 else None
    return {"version": VERSION, "as_of": stamp, "state": state,
            "current_adverse_fields": current, "persistent_fields": persistent,
            "current_domains": domains, "persistent_domains": persistent_domains,
            "improving_fields": improving, "field_evidence": evidence,
            "comparable_fields": comparable, "conflicted_fields": sorted(conflicts & set(FIELDS)),
            "subjective": {"current": subjective or None, "recent_reports": history,
                           "adverse_dates": sorted(bad_dates), "persistent": repeated_report},
            "session_action": session, "quality_policy": quality,
            "quality_delay_days": delay, "allow_progression": quality == "normal",
            "weekly_factor": factor, "weekly_reduction_reason": weekly_reason,
            "reassess_on": (day+timedelta(days=1)).isoformat(),
            "reasons": reasons,
            "heuristics": {"observation_days": 3, "baseline_days": 7, "minimum_baseline_samples": 3,
                           "persistent_adverse_days": 2, "moderate_remaining_volume_factor": .85,
                           "corroborated_remaining_volume_factor": .75},
            "interpretation": "An isolated observation is not persistent fatigue. RHR and HRV share one domain; good HRV cannot cancel a stated symptom. Missing reports are unknown. Trend/count/deload rules are product heuristics, not validated diagnostic or safety thresholds."}
