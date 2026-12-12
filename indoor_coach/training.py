"""Observed indoor-cycling history shared by trends and scheduling."""
from datetime import date, timedelta

from .metrics import _num
from .provenance import classify_source, canonical_source

RIDE_SPORTS = {"ride", "virtualride", "cycling", "indoorcycling", "indoor_cycling",
               "virtual_ride", "virtual cycling", "indoor cycling"}


def exclusion(row, quarantined=()):
    if row.get("id") in quarantined:
        return "quarantined"
    if classify_source(row) != "independent":
        return "source_unavailable"
    if row.get("indoor") is not True or str(row.get("sport", "")).lower() not in RIDE_SPORTS:
        return "outside_indoor_cycling_scope"
    provenance = row.get("value_provenance")
    if provenance in ("self_reported", "estimated") or (provenance is None and canonical_source(row.get("source")) == "MANUAL"):
        return "unmeasured_values"
    return None


def daily_history(activities, as_of, ftp, *, days=28, training_days=(), sync_days=None, quarantined=()):
    anchor = date.fromisoformat(as_of)
    start = anchor-timedelta(days=days-1)
    statuses = {r["date"]: r["status"] for r in training_days}
    by_day = {}
    for row in activities:
        if start.isoformat() <= row.get("date", "") <= as_of:
            by_day.setdefault(row["date"], {})[row["id"]] = row
    out = []
    for i in range(days):
        day = (start+timedelta(days=i)).isoformat()
        recorded = list(by_day.get(day, {}).values())
        relevant, blocked = [], []
        for row in recorded:
            reason = exclusion(row, quarantined)
            # Known outdoor / non-cycling activity is outside this metric's scope.
            if reason == "outside_indoor_cycling_scope" and (row.get("indoor") is False or
                    row.get("sport") and str(row["sport"]).lower() not in RIDE_SPORTS):
                continue
            if reason:
                blocked.append(reason)
            else:
                relevant.append(row)
        durations = [_num(r.get("duration_s")) for r in relevant]
        powers = [_num(r.get("normalized_power_w")) for r in relevant]
        # A valid recorded session remains evidence even when the whole day is incomplete.
        observed = [{"id": r["id"], "date": day, "duration_minutes": d/60,
                     "intensity_factor": p/ftp if ftp and p is not None and p > 0 else None,
                     "tss": d/3600*(p/ftp)**2*100 if ftp and p is not None and p > 0 else None}
                    for r, d, p in zip(relevant, durations, powers) if d is not None and d > 0]
        known_minutes = sum(s["duration_minutes"] for s in observed)
        explicit = statuses.get(day)
        sync = (sync_days or {}).get(day)
        issues = sorted(set(blocked))
        if explicit == "rest" and (relevant or blocked):
            issues.append("rest_conflicts_with_activity")
        if sync == "partial":
            issues.append("partial_sync")
        all_duration = bool(relevant) and all(d is not None and d > 0 for d in durations)
        complete = bool(explicit == "complete" or explicit is None and sync == "success") and all_duration and not issues
        rest = explicit == "rest" and not relevant and not issues
        load_valid = complete and ftp and all(p is not None and p > 0 for p in powers)
        tss = (sum(d/3600*(p/ftp)**2*100 for d, p in zip(durations, powers))
               if load_valid else 0.0 if rest else None)
        status = "rest" if rest else "complete" if complete else "incomplete" if recorded or issues else "unknown"
        load_status = ("known" if tss is not None else "ftp_missing" if complete and not ftp
                       else "power_missing" if complete else "unknown_day" if status == "unknown"
                       else "incomplete_day")
        out.append({"date": day, "status": status, "load_status": load_status, "minutes": round(known_minutes, 2) if complete else 0.0 if rest else None,
                    "known_minutes": round(known_minutes, 2), "tss": tss,
                    "activity_count": len(relevant), "observed_sessions": observed, "issues": issues,
                    "coverage_basis": "explicit_day_record" if explicit else
                                      "icu_inventory" if sync == "success" else "unconfirmed"})
    return out


def recent_history(daily):
    """Four consecutive seven-day blocks ending on the requested as_of."""
    weeks = []
    for offset in range(0, min(28, len(daily)), 7):
        rows = daily[max(0, len(daily)-offset-7):len(daily)-offset]
        complete = len(rows) == 7 and all(r["minutes"] is not None for r in rows)
        load_complete = complete and all(r["tss"] is not None for r in rows)
        weeks.append({"start": rows[0]["date"], "end": rows[-1]["date"], "complete": complete,
                      "minutes": round(sum(r["minutes"] for r in rows), 2) if complete else None,
                      "tss": round(sum(r["tss"] for r in rows), 2) if load_complete else None,
                      "sessions": sum(r["activity_count"] for r in rows) if complete else None,
                      "known_minutes": round(sum(r["known_minutes"] for r in rows), 2),
                      "known_sessions": sum(len(r["observed_sessions"]) for r in rows)})
    return {"scope": "recorded measured indoor cycling only; other sport load is not included",
            "weeks": weeks, "latest_known_minutes": sum(r["known_minutes"] for r in daily[-7:]),
            "observed_sessions": [s for r in daily for s in r["observed_sessions"]],
            "complete_weeks": sum(w["complete"] for w in weeks),
            "caveat": "A successful ICU inventory does not prove every real-world workout was uploaded; zero days require explicit rest."}
