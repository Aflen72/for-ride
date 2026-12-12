"""Read-only Mi Fitness CN ingestion. Credentials stay in the connector process."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_DEVICE = "Xiaomi Smart Band 11"
DEFAULT_TIMEZONE = "Asia/Shanghai"
HEALTH_FIELDS = ("sleep_hours", "hrv_ms", "resting_hr_bpm", "bedtime",
                 "deep_sleep_pct", "light_sleep_pct")
FIELD_SOURCES = {
    "sleep_hours": ("local", "cloud"), "bedtime": ("local", "cloud"),
    "resting_hr_bpm": ("local", "cloud"), "hrv_ms": ("cloud",),
    "deep_sleep_pct": ("local", "cloud"), "light_sleep_pct": ("local", "cloud"),
}


class SourceError(RuntimeError):
    """Only a stable, non-sensitive reason crosses the connector boundary."""
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def repo_path():
    configured = os.environ.get("MIFITNESS_REPO", "").strip()
    return Path(configured) if configured else Path(__file__).resolve().parents[2] / "mi-fitness-mcp-cn"


def config_path(repo):
    return Path(repo) / "_data" / "mi-fitness-mcp" / "config" / "config.json"


def local_db_path(repo):
    explicit = os.environ.get("MIFITNESS_DB", "").strip()
    if explicit:
        return Path(explicit)
    path = config_path(repo)
    if path.is_file():
        try:
            configured = json.loads(path.read_text(encoding="utf-8")).get("database_path")
        except (ValueError, OSError) as exc:
            raise SourceError("invalid_connector_config") from exc
        if configured:
            target = Path(configured)
            return target if target.is_absolute() else Path(repo) / target
    return Path(repo) / "_data" / "mi-fitness-mcp" / "data" / "mi_fitness.db"


def _num(value, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise SourceError("invalid_value")
    return value


def _local_time(value, zone):
    try:
        stamp = datetime.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise SourceError("invalid_timestamp") from exc
    # Guessing a timezone for an offset-free timestamp can move a record by a day.
    if stamp.tzinfo is None:
        raise SourceError("timestamp_without_offset")
    return stamp.astimezone(zone)


def _scope(user):
    return hashlib.sha256(("mi-fitness:" + str(user)).encode()).hexdigest()


def _open_local(path):
    if not path.is_file():
        raise SourceError("database_not_found")
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return db
    except sqlite3.Error as exc:
        raise SourceError("database_unavailable") from exc


def _rows(db, table, column, start, end, *, timestamps=True):
    # Table/column names are fixed by callers; date parameters are bound values.
    # Offset-aware timestamps may cross the requested local day boundary.
    lo = (start - timedelta(days=1)).isoformat() if timestamps else start.isoformat()
    hi = (end + timedelta(days=2)).isoformat() if timestamps else (end + timedelta(days=1)).isoformat()
    return db.execute(f"SELECT * FROM {table} WHERE {column}>=? AND {column}<?", (lo, hi))


def _account_scope(db):
    users = set()
    for table in ("sleep_sessions", "heart_rate_samples", "daily_activity",
                  "spo2_samples", "stress_samples", "workouts"):
        users.update(row[0] for row in db.execute(
            f"SELECT DISTINCT user_id FROM {table}") if row[0])
    if len(users) > 1:
        raise SourceError("multiple_accounts")
    return _scope(next(iter(users))) if users else None


def _stages(value, asleep):
    if not value:
        return {}
    try:
        rows = json.loads(value) if isinstance(value, str) else value
        minutes = {}
        for row in rows:
            name = row["stage"]
            if name not in ("deep", "light", "rem", "awake"):
                raise SourceError("invalid_sleep_stages")
            minutes[name] = minutes.get(name, 0) + _num(row["minutes"], 0, 1440)
    except (ValueError, TypeError, KeyError) as exc:
        raise SourceError("invalid_sleep_stages") from exc
    if not {"deep", "light", "rem"} <= minutes.keys():
        return {}
    known = sum(minutes[name] for name in ("deep", "light", "rem"))
    # Missing stages are not zeros. Keep percentages absent for partial coverage.
    if not asleep or abs(known - asleep) > 1:
        return {}
    return {name + "_sleep_pct": round(minutes[name] / asleep * 100, 1)
            for name in ("deep", "light") if name in minutes}


def read_local(path, days, end, timezone=DEFAULT_TIMEZONE):
    """Read one account, using wake date and the latest reported daily resting HR."""
    zone = ZoneInfo(timezone)
    start = end - timedelta(days=days - 1)
    db = _open_local(Path(path))
    rejected = 0
    sleep, resting, extras = {}, {}, {}
    try:
        scope = _account_scope(db)
        for raw in _rows(db, "sleep_sessions", "end_at", start, end):
            row = dict(raw)
            try:
                wake = _local_time(row["end_at"], zone)
                bed = _local_time(row["start_at"], zone)
                day = wake.date().isoformat()
                if not start <= wake.date() <= end or row["is_nap"]:
                    continue
                minutes = _num(row["time_asleep_minutes"], 0, 1440)
                if wake <= bed or minutes > (wake - bed).total_seconds() / 60 + 1:
                    raise SourceError("invalid_sleep_duration")
                if not minutes:
                    continue
                values = {"date": day, "sleep_hours": round(minutes / 60, 2),
                          "bedtime": bed.strftime("%H:%M")}
                values.update(_stages(row["stages"], minutes))
                candidate = {"values": values, "minutes": minutes,
                             "start": bed.isoformat(), "end": wake.isoformat()}
                if day not in sleep or (minutes, candidate["end"]) > (sleep[day]["minutes"], sleep[day]["end"]):
                    sleep[day] = candidate
            except SourceError:
                rejected += 1
        # Preserve all-day HR descriptively; never substitute it for resting HR.
        hr_samples = {}
        for raw in _rows(db, "heart_rate_samples", "timestamp", start, end):
            try:
                stamp = _local_time(raw["timestamp"], zone)
                if not start <= stamp.date() <= end:
                    continue
                bpm = _num(raw["bpm"], 25, 250)
                day = stamp.date().isoformat()
                hr_samples.setdefault(day, []).append(bpm)
                if raw["sample_type"] == "resting":
                    if day not in resting or stamp > resting[day][0]:
                        resting[day] = (stamp, bpm)
            except SourceError:
                rejected += 1
        for day, values in hr_samples.items():
            extras[day] = {"date": day, "hr_samples": len(values),
                           "hr_avg": round(sum(values) / len(values), 1),
                           "hr_min": min(values), "hr_max": max(values)}
        for raw in _rows(db, "daily_activity", "date", start, end, timestamps=False):
            try:
                day = date.fromisoformat(raw["date"]).isoformat()
                item = extras.setdefault(day, {"date": day})
                for field, maximum in (("steps", 200000), ("distance_m", 2000000),
                                       ("active_kcal", 20000), ("active_minutes", 1440)):
                    if raw[field] is not None:
                        item[field] = _num(raw[field], 0, maximum)
            except (SourceError, ValueError):
                rejected += 1
        for table, field, output, bounds in (
                ("spo2_samples", "spo2_pct", "spo2", (1, 100)),
                ("stress_samples", "stress_score", "stress", (0, 100))):
            grouped = {}
            for raw in _rows(db, table, "timestamp", start, end):
                try:
                    stamp = _local_time(raw["timestamp"], zone)
                    if start <= stamp.date() <= end:
                        value = _num(raw[field], *bounds)
                        grouped.setdefault(stamp.date().isoformat(), []).append(value)
                except SourceError:
                    rejected += 1
            for day, values in grouped.items():
                item = extras.setdefault(day, {"date": day})
                item[output + "_avg"] = round(sum(values) / len(values), 1)
                item[output + ("_min" if output == "spo2" else "_max")] = min(values) if output == "spo2" else max(values)
        for raw in _rows(db, "workouts", "start_at", start, end):
            try:
                stamp = _local_time(raw["start_at"], zone)
                if not start <= stamp.date() <= end:
                    continue
                minutes = _num(raw["duration_minutes"], 0, 1440)
                item = extras.setdefault(stamp.date().isoformat(), {"date": stamp.date().isoformat()})
                item["mi_workouts"] = item.get("mi_workouts", 0) + 1
                item["mi_workout_minutes"] = item.get("mi_workout_minutes", 0) + minutes
            except SourceError:
                rejected += 1
        records = {day: data["values"] for day, data in sleep.items()}
        for day, (_, bpm) in resting.items():
            records.setdefault(day, {"date": day})["resting_hr_bpm"] = bpm
        return {"records": list(records.values()), "extras": list(extras.values()),
                "scope": scope, "rejected_rows": rejected,
                "sleep_sessions": {day: {"start": row["start"], "end": row["end"]} for day, row in sleep.items()},
                "resting_hr_method": "latest reported resting sample per local day"}
    except (sqlite3.Error, IndexError) as exc:
        raise SourceError("incompatible_or_unreadable_database") from exc
    finally:
        db.close()


def fetch_cloud(repo, days, end, timezone=DEFAULT_TIMEZONE):
    """Isolate imports, login and asyncio in a bounded child process."""
    request = {"repo": str(repo), "days": days, "end": end.isoformat(), "timezone": timezone}
    try:
        process = subprocess.run(
            [sys.executable, "-m", "indoor_coach.mifitness_worker"],
            input=json.dumps(request), encoding="utf-8", capture_output=True,
            cwd=str(Path(__file__).resolve().parents[1]), timeout=120)
    except subprocess.TimeoutExpired as exc:
        raise SourceError("cloud_timeout") from exc
    if process.returncode:
        raise SourceError("cloud_process_failed")
    try:
        result = json.loads(process.stdout)
        if result["status"] == "failed":
            raise SourceError(result["reason"])
        if not isinstance(result["records"], list):
            raise ValueError()
    except (ValueError, TypeError, KeyError) as exc:
        raise SourceError("invalid_cloud_response") from exc
    return result


def collect(days=7, end=None, device=DEFAULT_DEVICE, repo=None,
            cloud=True, timezone=DEFAULT_TIMEZONE):
    zone = ZoneInfo(timezone)
    end = end or datetime.now(zone).date()
    repo = repo or repo_path()
    result = {"sources": {}, "records": {}, "extras": [], "timezone": timezone,
              "oldest": (end - timedelta(days=days - 1)).isoformat(), "newest": end.isoformat(),
              "device": device, "device_identity": "user_configured_label"}
    payloads = {}
    for name, read in (("local", lambda: read_local(local_db_path(repo), days, end, timezone)),
                       ("cloud", lambda: fetch_cloud(repo, days, end, timezone))):
        if name == "cloud" and not cloud:
            result["sources"][name] = {"status": "disabled"}
            continue
        try:
            data = read()
            payloads[name] = data
            result["records"]["mifitness_" + name] = data["records"]
            skipped = data.get("rejected_rows", 0)
            invalid = data.get("invalid_fields", 0)
            result["sources"][name] = {"status": "partial" if skipped or invalid else "success" if data["records"] or data.get("extras") else "empty",
                                       "records": len(data["records"]), "rejected_rows": skipped, "invalid_fields": invalid,
                                       "invalid_field_counts": data.get("invalid_field_counts", {})}
        except SourceError as exc:
            result["sources"][name] = {"status": "failed", "reason": exc.reason}
    local_scope = payloads.get("local", {}).get("scope")
    cloud_scope = payloads.get("cloud", {}).get("scope")
    if (local_scope and cloud_scope and local_scope != cloud_scope) or result["sources"].get("local", {}).get("reason") == "multiple_accounts":
        result["records"] = {}
        result["status"] = "failed"
        result["reason"] = "account_mismatch_or_multiple_accounts"
        return result
    for rows in result["records"].values():
        for row in rows:
            # The configured label applies to sleep and RHR too. Without it,
            # source-separated comparisons incorrectly reject local-only feeds.
            row["device"] = device
    result["extras"] = payloads.get("local", {}).get("extras", [])
    states = [item["status"] for item in result["sources"].values() if item["status"] != "disabled"]
    result["status"] = ("failed" if all(state == "failed" for state in states)
                        else "partial" if any(state in ("failed", "partial") for state in states)
                        else "success" if any(state == "success" for state in states) else "empty")
    result["context"] = {name: {k: data[k] for k in ("sleep_sessions", "resting_hr_method", "sleep_stage_basis") if k in data}
                         for name, data in payloads.items()}
    return result


def freshness(repo=None, today=None):
    today = today or datetime.now(ZoneInfo(DEFAULT_TIMEZONE)).date()
    try:
        data = read_local(local_db_path(repo or repo_path()), 60, today)
    except SourceError as exc:
        return {"status": "failed", "reason": exc.reason, "newest_sleep_day": None, "age_days": None}
    newest = max((r["date"] for r in data["records"] if r.get("sleep_hours") is not None), default=None)
    return {"status": "success" if newest else "empty", "newest_sleep_day": newest,
            "age_days": (today - date.fromisoformat(newest)).days if newest else None}


def field_freshness(rows, today=None):
    today = today or datetime.now(ZoneInfo(DEFAULT_TIMEZONE)).date()
    result = {}
    for field in HEALTH_FIELDS:
        dates = [row["date"] for row in rows if row.get(field) is not None and row.get("date", "") <= today.isoformat()]
        newest = max(dates) if dates else None
        result[field] = {"newest_day": newest,
                         "age_days": (today - date.fromisoformat(newest)).days if newest else None,
                         "sources": list(FIELD_SOURCES[field])}
    return result


def one_sided_gap(freshness, limit=2):
    ages = [row["age_days"] for row in freshness.values() if row["age_days"] is not None]
    if not ages or min(ages) > limit:
        return []
    # The resting-heart-rate feed is independent from the sleep feed in both
    # stores. A second connector does not make a stale measurement current.
    return [field for field, row in freshness.items()
            if (len(row["sources"]) == 1 or field == "resting_hr_bpm")
            and (row["age_days"] is None or row["age_days"] > limit)]
