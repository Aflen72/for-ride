"""Explainable quality selection from measured exposure and current recovery evidence."""
from datetime import date, timedelta
from .metrics import _num
from .recovery import assess as assess_recovery

RECOVERY_FIELDS = ("sleep_hours", "hrv_ms", "resting_hr_bpm")
WORK_FRACTION_CAP = .25


def assess(analysis, day, ftp, requested):
    decision = assess_recovery(analysis, day)
    fresh = analysis.get("as_of") == day.isoformat() and analysis.get("data_age_days", 0) == 0
    dimensions = analysis.get("dimensions", {})
    conflicts = {field for issue in analysis.get("data_review", {}).get("issues", [])
                 if issue["code"] == "source_conflicts" for row in issue["evidence"]
                 if row["date"] == day.isoformat() for field in row["fields"]}
    comparable = [key for key in RECOVERY_FIELDS
                  if fresh and key not in conflicts and _num(dimensions.get(key, {}).get("current")) is not None
                  and dimensions[key].get("reference", {}).get("sample_count", 0) >= 3]
    flags = analysis.get("caution_flags", []) if fresh else []
    subjective = analysis.get("subjective_recovery") or {}
    subjective_fresh = subjective.get("date") == day.isoformat()
    reported_recovered = subjective_fresh and subjective.get("status") == "reported_recovered"
    if subjective_fresh and subjective.get("status") == "caution":
        flags = flags+["athlete_reported_recovery_concern"]
    recovery = {"decision": decision, "status": "caution" if decision["quality_policy"] == "pause_until_review" else "supported_current" if len(comparable) >= 2
                else "limited_current" if comparable else "unavailable_current",
                "comparable_fields": comparable, "subjective_report": subjective if subjective_fresh else None, "current_health_available": fresh,
                "missing_current_fields": [k for k in RECOVERY_FIELDS
                                           if not fresh or _num(dimensions.get(k, {}).get("current")) is None],
                "unmatched_current_fields": [k for k in RECOVERY_FIELDS
                    if fresh and _num(dimensions.get(k, {}).get("current")) is not None and k not in comparable],
                "conflicted_current_fields": sorted(conflicts & set(RECOVERY_FIELDS)),
                "current_flags": flags,
                "field_evidence": {k: {"date":analysis["as_of"], "current":dimensions[k]["current"],
                                      "reference":dimensions[k]["reference"], "delta":dimensions[k].get("delta"),
                                      "status":dimensions[k].get("status")} for k in comparable},
                "latest_missing_observations": {k:dimensions.get(k, {}).get("latest_observation") for k in RECOVERY_FIELDS
                                               if fresh and dimensions.get(k, {}).get("current") is None},
                "reference_samples_per_field_required": 3,
                "interpretation": "No flag is not proof of recovery. Missing fields do not count as abnormal."}
    history = analysis.get("training_history") or {}
    observed = [s for s in history.get("observed_sessions", [])
                if (day-timedelta(days=27)).isoformat() <= s["date"] <= day.isoformat()]
    foundation = [s for s in observed if s["duration_minutes"] >= 20 and _num(s.get("intensity_factor")) is not None]
    days = sorted({s["date"] for s in foundation})
    span = (date.fromisoformat(days[-1])-date.fromisoformat(days[0])).days if days else 0
    latest_age = (day-date.fromisoformat(days[-1])).days if days else None
    recent = [s for s in foundation if s["date"] >= (day-timedelta(days=13)).isoformat()]
    exposure = [s for s in recent if s["duration_minutes"] >= 30 and s["intensity_factor"] >= .8]
    threshold = [s for s in recent if s["duration_minutes"] >= 45 and s["intensity_factor"] >= .9]
    exposure_days, threshold_days = len({s["date"] for s in exposure}), len({s["date"] for s in threshold})
    history_evidence = {
        "measured_training_days": len(days), "minimum_training_days": 4, "span_days": span, "minimum_span_days": 7,
        "latest_measured_training_age_days": latest_age, "maximum_latest_age_days": 7,
        "recent_subthreshold_exposure_days": exposure_days, "recent_threshold_exposure_days": threshold_days,
        "exposure_activity_ids": [s["id"] for s in exposure], "threshold_activity_ids": [s["id"] for s in threshold],
        "basis": "Whole-ride NP/current FTP proxies, not measured interval minutes, historical FTP or physiological thresholds.",
        "exposure_heuristics": {"window_days":14,"subthreshold_min_minutes":30,"subthreshold_min_if":.8,
                                "threshold_min_minutes":45,"threshold_min_if":.9,"repeated_days":2},
        "complete_weeks_required": False,
        "dose_scope": "Initial trial selection only; confirmed completion and response take precedence over these proxies."}
    # Includes known recalled hard sessions for spacing, never as measured adaptation evidence.
    hard = {s["date"] for s in observed if _num(s.get("intensity_factor")) is not None
            and (s["duration_minutes"] >= 30 and s["intensity_factor"] >= .8
                 or s["duration_minutes"] >= 10 and s["intensity_factor"] >= .9)}
    hard.update(a["date"] for a in analysis.get("activities", [])
                if (day-timedelta(days=6)).isoformat() <= a["date"] <= day.isoformat()
                and _num(a.get("intensity_factor")) is not None and a["intensity_factor"] >= .85
                and (_num(a.get("duration_minutes")) or 0) >= 10)
    blocked, notes, choices = [], [], []
    load = analysis.get("load", {})
    uncertain_load = bool(load.get("tss_includes_estimates") or load.get("incomplete_due_to_partial_sync")
                          or load.get("restricted_count") or load.get("unknown_source_count"))
    latest_week = (history.get("weeks") or [{}])[0]
    if not ftp:
        blocked.append("ftp_missing")
    if decision["quality_policy"] == "pause_until_review":
        blocked.append("persistent_recovery_concern" if decision["weekly_factor"] < 1 else "reported_symptoms_require_review")
    if decision["state"] in ("isolated_signal","acute_concern"):
        notes.append(decision["state"]+"_recheck_without_blanket_deload")
    if not comparable and not reported_recovered:
        blocked.append("current_recovery_unavailable")
    if len(days) < 4 or span < 7 or latest_age is None or latest_age > 7:
        blocked.append("measured_training_foundation_insufficient")
    if latest_week.get("complete") and latest_week.get("minutes") == 0:
        blocked.append("confirmed_rest_reentry")
    if recovery["missing_current_fields"] or recovery["unmatched_current_fields"]:
        notes.append("partial_recovery_evidence")
    if reported_recovered and not comparable:
        recovery["status"] = "subjective_only_current"
        notes.append("athlete_report_supports_history_based_dose")
    if uncertain_load:
        notes.append("unmeasured_or_partial_load_context")
    if requested != "conservative" and not blocked:
        selected = ("threshold" if threshold_days >= 2 else "sweet_spot") if requested == "auto" else requested
        standard = threshold_days >= 2 if selected in ("threshold", "short_intervals") else exposure_days >= 2
        if decision["state"] == "acute_concern":
            standard = False
            notes.append("acute_concern_recheck_before_entry")
        choices = [(selected, dose) for dose in (("standard", "entry") if standard else ("entry",))]
        if not standard:
            notes.append("initial_trial_dose_from_training_history")
    return {"requested_protocol": requested, "recovery": recovery, "history": history_evidence,
            "blocked_reasons": blocked if requested != "conservative" else [],
            "notes": notes, "candidates": [{"protocol": name, "dose": dose} for name,dose in choices],
            "recent_challenging_dates": sorted(hard), "maximum_planned_quality_sessions": 1,
            "maximum_challenging_days_per_rolling_seven_days": 2,
            "minimum_quality_spacing_calendar_days": 2,
            "challenging_session_heuristics": {"measured":[{"minimum_minutes":30,"minimum_if":.8},
                                                           {"minimum_minutes":10,"minimum_if":.9}],
                                               "recent_summary_including_self_report":{"minimum_minutes":10,"minimum_if":.85}},
            "maximum_work_fraction": WORK_FRACTION_CAP,
            "requires_session_day_recheck": bool(choices),
            "session_day_recheck": "Recheck available recovery data, recent trend and how you feel on the session day. This is conditional: if still unrecovered, symptomatic or warm-up feels abnormally hard, defer the work bouts rather than catch up later.",
            "heuristics": "Evidence counts, IF proxies, dose tiers, spacing and work fraction limits are transparent product heuristics, not validated readiness or injury-risk thresholds."}
