r"""Scheduled Mi Fitness -> local SQLite sync for the indoor-coach plugin.

The plugin reads sleep/resting-HR/bedtime from the mi-fitness-mcp local database,
which is only written by `mi-fitness-mcp sync`. That database lives under the
connector's redirect (`<repo>/_data/...`), not the tool's default
`%LOCALAPPDATA%\mi-fitness-mcp`, so a plain `mi-fitness-mcp sync` would update the
wrong file. This wrapper applies the same redirect the plugin uses.

Run manually:  python tools/sync_mifitness_local.py [days]
Exit codes:    0 ok, 1 connect failed / no credential, 2 sync reported errors
"""
from __future__ import annotations

import asyncio
import datetime
import os
import pathlib
import sys

PLUGIN_ROOT = pathlib.Path(__file__).resolve().parents[1]  # .../for-ride
LOG = PLUGIN_ROOT / "_tmp" / "mi_sync.log"
DEFAULT_DAYS = 3


def log(message: str) -> None:
    line = f"{datetime.datetime.now().isoformat(timespec='seconds')} {message}"
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def main() -> int:
    sys.path.insert(0, str(PLUGIN_ROOT))
    from indoor_coach import mifitness

    repo = mifitness.repo_path()
    from indoor_coach.mifitness_worker import prepare_connector
    config = prepare_connector(repo)

    from mi_fitness_mcp.adapters.mi_fitness_cloud import MiFitnessCloudAdapter
    from mi_fitness_mcp.auth import load_mi_fitness_token
    from mi_fitness_mcp.services.sync_service import SyncService
    from mi_fitness_mcp.storage import Database

    days = DEFAULT_DAYS
    if len(sys.argv) > 1:
        try:
            days = max(1, min(90, int(sys.argv[1])))
        except ValueError:
            log(f"invalid day count {sys.argv[1]!r}; using {DEFAULT_DAYS}")
    end = datetime.date.today()
    start = end - datetime.timedelta(days=days - 1)

    user_id, token = load_mi_fitness_token()
    if not user_id or not token:
        log("FAIL no Mi Fitness credential in keyring; re-run setup / QR login")
        return 1

    async def run() -> int:
        adapter = MiFitnessCloudAdapter(user_id=user_id, pass_token=token, region=config.region)
        adapter.http_timeout = config.http_timeout_seconds
        adapter.request_retries = config.request_retries
        adapter.max_pages = config.max_pages
        if not await adapter.connect():
            log("FAIL connector login rejected")
            return 1
        service = SyncService(adapter, Database(config.database_path),
                              config.default_lookback_days, config.sync_chunk_days)
        try:
            result = await service.sync_many(None, start.isoformat(), end.isoformat(), False)
        finally:
            await adapter.close()
        for item in result["results"]:
            log(f"{item['status']:<6} {item['data_type']:<20} +{item.get('added')} "
                f"~{item.get('updated')} ={item.get('skipped')}")
        log(f"DONE {start}..{end} +{result['records_added']} ~{result['records_updated']} "
            f"({result['status']})")
        return 0 if result["status"] == "ok" else 2

    code = asyncio.run(run())

    # Step 2: merge local + cloud into the coach's own wellness store. Without this
    # the connector DB advances while the plugin keeps reading stale wellness, which
    # is exactly the one-sided gap this task exists to prevent.
    plugin_db = os.environ.get("INDOOR_COACH_DB")
    if code == 0 and plugin_db:
        try:
            from indoor_coach.service import Service

            service = Service(plugin_db)
            try:
                imported = service.call("sync_mifitness", {"days": max(days, 7)})
            finally:
                service.store.close()
            log(f"PLUGIN stored={imported.get('stored')} "
                f"hrv={imported.get('records_with_hrv')} "
                f"extras={imported.get('day_extras_stored')}")
            if imported.get("status") in ("failed", "partial"):
                log(f"PLUGIN {imported['status']}: inspect data_health for source diagnostics")
                return 2
        except Exception as exc:  # noqa: BLE001 - surfaced in the log, not raised
            log(f"FAIL plugin import: {type(exc).__name__}")
            return 2
    elif code == 0:
        log("SKIP plugin import: INDOOR_COACH_DB not set")

    # Step 3: keep per-sample streams current, or intra-ride analysis silently ages.
    if code == 0 and plugin_db:
        if not os.environ.get("INTERVALS_API_KEY"):
            log("SKIP streams: no INTERVALS_API_KEY")
            return code
        try:
            from indoor_coach.service import Service

            service = Service(plugin_db)
            try:
                fetched = service.call("sync_streams", {
                    "oldest": (end - datetime.timedelta(days=13)).isoformat(),
                    "newest": end.isoformat(), "max_activities": 6})
            finally:
                service.store.close()
            log(f"STREAMS stored={len(fetched.get('stored', []))} "
                f"failed={len(fetched.get('failed', []))}")
        except Exception as exc:  # noqa: BLE001
            log(f"FAIL streams: {type(exc).__name__}")
            return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
