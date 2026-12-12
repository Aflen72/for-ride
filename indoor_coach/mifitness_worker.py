"""Optional Mi Fitness cloud adapter, executed outside the MCP host process."""
import asyncio
import contextlib
from datetime import date, timedelta
import io
import json
import logging
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from .mifitness import SourceError, config_path, local_db_path, _num, _local_time, _scope


def prepare_connector(repo):
    """Import the existing checkout without changing platformdirs or config files."""
    repo = Path(repo).resolve()
    if not (repo / "src" / "mi_fitness_mcp").is_dir():
        raise SourceError("connector_not_found")
    for directory in (repo / "vendor", repo / "src"):
        if directory.is_dir():
            sys.path.insert(0, str(directory))
    path = config_path(repo)
    if not path.is_file():
        raise SourceError("connector_not_configured")
    from mi_fitness_mcp.config import Config
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
        values["database_path"] = local_db_path(repo).resolve()
        logs = Path(values.get("logs_path") or repo / "_data" / "mi-fitness-mcp" / "log" / "mi_fitness.log")
        values["logs_path"] = logs if logs.is_absolute() else repo / logs
        return Config(**values)
    except (ValueError, OSError) as exc:
        raise SourceError("invalid_connector_config") from exc


async def read_sleep(adapter, days, end, timezone):
    """Normalize each raw sleep item directly; no cross-session parser callback."""
    zone = ZoneInfo(timezone)
    start = end - timedelta(days=days - 1)
    selected = {}
    rejected = 0
    invalid_field_counts = {"hrv_ms": 0, "sleep_stages": 0}
    items = await adapter._fetch_key("sleep", (start - timedelta(days=1)).isoformat(), end.isoformat())
    if not isinstance(items, list):
        raise SourceError("invalid_cloud_response")
    for item in items:
        try:
            payload = adapter._parse_value(item)
            if payload.get("is_nap", False):
                continue
            offset = int(item.get("zone_offset", 0) or 0)
            start_stamp = payload.get("bedtime") or payload.get("device_bedtime") or payload.get("bed_timestamp")
            end_stamp = payload.get("wake_up_time") or payload.get("device_wake_up_time") or payload.get("out_bed_timestamp") or item.get("time")
            if not start_stamp or not end_stamp:
                raise SourceError("invalid_timestamp")
            bed = adapter._timestamp_to_datetime(start_stamp, offset).astimezone(zone)
            wake = adapter._timestamp_to_datetime(end_stamp, offset).astimezone(zone)
            if not start <= wake.date() <= end:
                continue
            duration = payload.get("duration") or (wake - bed).total_seconds() / 60
            awake = payload.get("awake_duration") or payload.get("sleep_awake_duration") or 0
            minutes = _num(duration, 0, 1440) - _num(awake, 0, 1440)
            if minutes < 0 or wake <= bed or minutes > (wake - bed).total_seconds() / 60 + 1:
                raise SourceError("invalid_sleep_duration")
            if not minutes:
                continue
            row = {"date": wake.date().isoformat(), "sleep_hours": round(minutes / 60, 2),
                   "bedtime": bed.strftime("%H:%M")}
            hrv = payload.get("avg_hrv")
            if hrv is not None:
                try:
                    row["hrv_ms"] = _num(hrv, 0.001, 1000)
                    row["hrv_type"] = "XIAOMI_OVERNIGHT"
                except SourceError:
                    invalid_field_counts["hrv_ms"] += 1
            stage_values = [payload.get("sleep_" + name + "_duration") for name in ("deep", "light", "rem")]
            if all(value is not None for value in stage_values):
                try:
                    deep, light, rem = [_num(value, 0, 1440) for value in stage_values]
                    stage_total = deep + light + rem
                    if stage_total > 0:
                        row["deep_sleep_pct"] = round(deep / stage_total * 100, 1)
                        row["light_sleep_pct"] = min(round(light / stage_total * 100, 1),
                                                    round(100 - row["deep_sleep_pct"], 1))
                    else:
                        invalid_field_counts["sleep_stages"] += 1
                except SourceError:
                    invalid_field_counts["sleep_stages"] += 1
            candidate = {"row": row, "minutes": minutes, "start": bed.isoformat(), "end": wake.isoformat()}
            old = selected.get(row["date"])
            if old is None or (minutes, candidate["end"]) > (old["minutes"], old["end"]):
                selected[row["date"]] = candidate
        except (SourceError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            rejected += 1
    return {"status": "success", "records": [value["row"] for value in selected.values()],
            "scope": _scope(adapter.user_id), "rejected_rows": rejected,
            "invalid_fields": sum(invalid_field_counts.values()), "invalid_field_counts": invalid_field_counts,
            "sleep_stage_basis": "share of reported deep/light/REM minutes; not a percentage of time in bed",
            "sleep_sessions": {day: {"start": value["start"], "end": value["end"]} for day, value in selected.items()}}


async def add_resting_hr(data, adapter, days, end, timezone):
    """Same daily selection as the local connector, scoped to explicit resting samples."""
    start = end-timedelta(days=days-1)
    zone = ZoneInfo(timezone)
    latest = {}
    try:
        records = await adapter._fetch_key("resting_heart_rate", start.isoformat(), end.isoformat())
        if not isinstance(records, list):
            raise SourceError("invalid_cloud_response")
    except Exception:
        data["resting_hr_method"] = "cloud_resting_key_unavailable"
        return data
    invalid = 0
    for item in records:
        try:
            payload = adapter._parse_value(item)
            stamp = payload.get("date_time") or item.get("time")
            moment = adapter._timestamp_to_datetime(stamp, int(item.get("zone_offset", 0) or 0)).astimezone(zone)
            if not start <= moment.date() <= end:
                continue
            bpm = _num(payload.get("bpm"), 25, 250)
            key = moment.date().isoformat()
            if key not in latest or moment > latest[key][0]:
                latest[key] = (moment, bpm)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, SourceError):
            invalid += 1
    rows = {r["date"]:r for r in data["records"]}
    for key, (_, bpm) in latest.items():
        rows.setdefault(key, {"date":key})["resting_hr_bpm"] = bpm
    data["records"] = [rows[k] for k in sorted(rows)]
    data["resting_hr_method"] = "last_explicit_resting_sample_by_local_day"
    data["invalid_field_counts"]["resting_hr_bpm"] = invalid
    data["invalid_fields"] += invalid
    return data


async def run(request):
    config = prepare_connector(request["repo"])
    from mi_fitness_mcp.adapters.mi_fitness_cloud import MiFitnessCloudAdapter, MiFitnessAuthenticationError
    from mi_fitness_mcp.auth import load_mi_fitness_token
    user, token = load_mi_fitness_token()
    if not user or not token:
        raise SourceError("credentials_unavailable")
    adapter = MiFitnessCloudAdapter(user_id=user, pass_token=token, region=config.region)
    adapter.http_timeout = config.http_timeout_seconds
    adapter.request_retries = 1
    adapter.max_pages = config.max_pages
    try:
        if not await adapter.connect():
            raise SourceError("cloud_connect_failed")
        params = (adapter, request["days"], date.fromisoformat(request["end"]), request["timezone"])
        data = await read_sleep(*params)
        return await add_resting_hr(data, *params)
    except MiFitnessAuthenticationError as exc:
        raise SourceError("authentication_required") from exc
    finally:
        await adapter.close()


def main():
    # Connector diagnostics may contain upstream details. Emit only our fixed codes.
    logging.disable(logging.CRITICAL)
    try:
        request = json.loads(sys.stdin.read())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = asyncio.run(run(request))
    except SourceError as exc:
        result = {"status": "failed", "reason": exc.reason}
    except ImportError:
        result = {"status": "failed", "reason": "connector_dependencies_unavailable"}
    except Exception:
        result = {"status": "failed", "reason": "cloud_read_failed"}
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
