"""Comparable, bounded-window relationships with provenance and missingness."""
from __future__ import annotations

from datetime import date, timedelta

from . import metrics
from .training import daily_history, exclusion, recent_history


def _series(wellness, provenance, field):
    """Read each source's own observations, including non-selected snapshots."""
    available = {r["date"] for r in wellness if metrics._num(r.get(field)) is not None}
    series, selected = {}, {}
    for meta in provenance:
        day = meta["date"]
        for source, snapshot in meta.get("sources", {}).items():
            value = metrics._num(snapshot.get(field))
            if value is None:
                continue
            available.add(day)
            device = snapshot.get("device")
            kind = snapshot.get("hrv_type") if field == "hrv_ms" else field
            if not source or not device or not kind:
                continue
            key = (source, device, kind)
            series.setdefault(key, {})[day] = value
            if meta.get("selected_sources", {}).get(field) == source:
                selected.setdefault(key, set()).add(day)
    used = {day for values in series.values() for day in values}
    coverage = [{"series": list(key), "days": len(values),
                 "selected_days": len(selected.get(key, set()))}
                for key, values in sorted(series.items())]
    return series, sorted(available-used), coverage


def _grouped_correlation(x_series, y_series, lag, start, end):
    blocks, unique_pairs = [], set()
    for gx, x in sorted(x_series.items()):
        for gy, y in sorted(y_series.items()):
            block = metrics.lag_correlation(x, y, lag, start=start, end=end)
            if not block["pairs"]:
                continue
            blocks.append({"x_series": list(gx), "y_series": list(gy), **block})
            unique_pairs.update((p["x"], p["y"]) for p in block["paired_dates"])
    # Select by coverage, never by coefficient, sign or statistical status.
    # Equal coverage favors a common source/device; remaining ties are lexical.
    primary = max(range(len(blocks)), key=lambda i: (
        blocks[i]["pairs"], blocks[i]["x_series"][:2] == blocks[i]["y_series"][:2]
    )) if blocks else None
    return {"status": "ok" if any(b["status"] == "ok" for b in blocks) else "insufficient_comparable_pairs",
            "groups": blocks, "pairs": len(unique_pairs),
            "pair_count_basis": "unique_date_pairs_across_groups",
            "primary_group_index": primary,
            "primary_selection": "largest_pair_count_then_same_source_device",
            "required_per_group": metrics.MIN_SAMPLES,
            "caveat": "Each side retains one stored source/device/measurement-type series. Cross-source pairs are labelled, never spliced or pooled. Groups can share dates and are not independent samples; manual type labels are declarations. Associations do not establish causation."}


def findings(zone, monotony, correlations, efficiency, decoupling):
    out = [f"心率分区：{zone['activities']} 场、{len(zone['groups'])} 套保存配置，分别统计，不推断极化形态"]
    usable = [r for r in monotony.get("weeks", []) if r["status"] == "ok"]
    out.append(f"室内骑行负荷单调性：可计算的完整周 {len(usable)}；"
               "未记录与因缺 FTP/功率无法计算负荷分开标记，不据此判断受伤风险")
    for label, block in correlations.items():
        if not block["groups"]:
            out.append(f"{label}：缺少可比较的配对数据")
            continue
        group = block["groups"][block["primary_group_index"]]
        context = f"{group['x_series']} / {group['y_series']}"
        if group["status"] == "ok":
            out.append(f"{label}：r = {group['r']}，n={group['pairs']}，{context}")
        elif group["status"] == "undefined_variance":
            out.append(f"{label}：n={group['pairs']}，变量无变异，相关系数未定义；{context}")
        else:
            out.append(f"{label}：同组配对 {group['pairs']} 天，未达 {group['required']} 天，暂不计算相关系数；{context}")
    out.append(f"整场 NP/HR：{efficiency['sessions']} 场描述值；不混合不同课型推断适应")
    if decoupling:
        for row in decoupling[:3]:
            if row.get("decoupling_pct") is not None:
                out.append(f"解耦 {row['date']}：{row['status']}，描述值 {row['decoupling_pct']}%；不据此诊断耐力")
            else:
                reason = ("旧抽样缓存，需重新同步原始活动流" if row["status"] == "legacy_downsampled"
                          else row["status"])
                out.append(f"解耦 {row['date']}：不可计算（{reason}）")
    else:
        out.append("解耦：窗口内没有可用的活动流，需先同步 streams")
    return out


def build(activities, wellness, streams, as_of, ftp, weeks=4, *,
          provenance=(), training_days=(), sync_days=None, quarantined=()):
    anchor = date.fromisoformat(as_of)
    start = (anchor-timedelta(days=weeks*7-1)).isoformat()
    in_window = [a for a in activities if start <= a.get("date", "") <= as_of]
    recent = [a for a in in_window if exclusion(a, quarantined) is None]
    excluded = [{"id": a.get("id"), "date": a.get("date"), "reason": exclusion(a, quarantined)}
                for a in in_window if exclusion(a, quarantined)]
    health = [w for w in wellness if start <= w["date"] <= as_of]
    provenance = [r for r in provenance if start <= r["date"] <= as_of]
    daily = daily_history(activities, as_of, ftp, days=weeks*7, training_days=training_days,
                          sync_days=sync_days, quarantined=quarantined)
    loads = {r["date"]: r["tss"] for r in daily if r["tss"] is not None}
    load_series = {("measured_indoor_cycling", "current_ftp", str(ftp)): loads}
    sleep, sleep_excluded, sleep_coverage = _series(health, provenance, "sleep_hours")
    hrv, hrv_excluded, hrv_coverage = _series(health, provenance, "hrv_ms")
    rhr, rhr_excluded, rhr_coverage = _series(health, provenance, "resting_hr_bpm")
    correlations = {
        "骑行负荷→次日静息心率": _grouped_correlation(load_series, rhr, 1, start, as_of),
        "骑行负荷→次日 HRV": _grouped_correlation(load_series, hrv, 1, start, as_of),
        "前夜睡眠↔醒来日静息心率": _grouped_correlation(sleep, rhr, 0, start, as_of),
        "前夜睡眠↔醒来日 HRV": _grouped_correlation(sleep, hrv, 0, start, as_of),
    }
    zone = metrics.zone_distribution(recent)
    monotony = metrics.monotony_strain({r["date"]: r["tss"] for r in daily}, weeks=weeks,
                                        day_status={r["date"]: r["load_status"] for r in daily}, window_start=start, window_end=as_of)
    efficiency = metrics.efficiency_trend(recent)
    decoupling = []
    eligible = {a["id"]: a for a in recent}
    for ident, payload in (streams or {}).items():
        if ident not in eligible or payload.get("date") != eligible[ident]["date"]:
            continue
        decoupling.append({"id": ident, "date": payload["date"],
                           **(metrics.decoupling(payload.get("streams") or {}, ftp=ftp) if payload.get("sampling") == "native" else {"status": "legacy_downsampled", "reason": "resync_streams_for_native_samples"})})
    decoupling.sort(key=lambda r: (r["date"], r["id"]), reverse=True)
    return {"as_of": as_of, "window": {"start": start, "end": as_of, "weeks": weeks, "days": weeks*7},
            "activities_considered": len(recent), "excluded_activities": excluded,
            "streams_available": [r["id"] for r in decoupling],
            "daily_load": daily, "history": recent_history(daily),
            "zone_distribution": zone, "monotony_strain": monotony, "correlations": correlations,
            "noncomparable_health_days": {"sleep_hours": sleep_excluded, "hrv_ms": hrv_excluded,
                                          "resting_hr_bpm": rhr_excluded},
            "health_series": {"sleep_hours": sleep_coverage, "hrv_ms": hrv_coverage,
                              "resting_hr_bpm": rhr_coverage},
            "time_alignment": {
                "load_response": "训练日 D 的负荷对应 D+1 醒来日指标，描述训练后恢复，不能倒推 D 开练前状态。",
                "sleep_health": "前夜睡眠与同一醒来日的 HRV/静息心率配对，属于同夜关系，不表示当日训练表现。",
            },
            "efficiency": efficiency, "decoupling": decoupling,
            "findings": findings(zone, monotony, correlations, efficiency, decoupling),
            "caveats": [
                "Current FTP is used for all recalculated load, not historical FTP; this is measured indoor cycling only.",
                "Explicit rest differs from missing uploads. Incomplete days cannot enter daily-load correlations or weekly monotony.",
                "Sleep belongs to wake date. Same-day sleep/HRV associations share a night and can share measurement error.",
                "Serial dependence, selected missing data, temperature, illness and other training confound correlations.",
                "Saved HR zones do not identify LT1/LT2. NP/HR ratios across unlike rides do not establish adaptation.",
                "Decoupling uses elapsed-weighted mean power/HR after disclosed trimming, not the NP-based TrainingPeaks formula.",
            ], "rule_version": metrics.VERSION}
