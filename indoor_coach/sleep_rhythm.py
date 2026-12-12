"""Wake-day sleep history. Elapsed sleep, clock timing and subjective recovery stay separate."""
from datetime import date, datetime, timedelta
from hashlib import sha256
from statistics import mean, median
from .metrics import _num

REFERENCE_HOURS = 7
VERSION = "sleep-1"


def episodes(batch):
    """Keep the main (non-nap) interval even after a narrower sync."""
    if batch.get("status") == "failed" or not batch.get("context"):
        return []
    result = []
    for key, context in batch.get("context", {}).items():
        source = "mifitness_"+key
        device = batch.get("device")
        if not device or key not in ("local","cloud"):
            continue
        for day, pair in (context or {}).get("sleep_sessions", {}).items():
            try:
                start = datetime.fromisoformat(pair["start"])
                end = datetime.fromisoformat(pair["end"])
                if (not start.tzinfo or not end.tzinfo or end.date().isoformat()!=day
                        or not 0 < (end-start).total_seconds() <= 86400):
                    continue
            except (ValueError, TypeError, KeyError):
                continue
            digest = sha256(f"{source}/{device}/{day}".encode()).hexdigest()
            result.append({"id":digest,"date":day,"source":source,"device":device,
                           "timezone":batch.get("timezone"),"start":start.isoformat(),"end":end.isoformat()})
    return result


def _clock(t):
    return t.hour*60+t.minute


def _shift(a,b):
    return (b-a+720)%1440-720


def _center(values):
    if not values:
        return None
    # Unwrap across midnight around the circular medoid.
    pivot = min(values,key=lambda x:sum(abs(_shift(x,y)) for y in values))
    return (pivot+round(median(_shift(pivot,x) for x in values)))%1440


def _hhmm(minute):
    return None if minute is None else f"{minute//60:02d}:{minute%60:02d}"


def _timing(rows, field):
    points = [r for r in rows if r.get(field) is not None]
    shifts = [abs(_shift(a[field],b[field])) for a,b in zip(points,points[1:])
              if b["day"]-a["day"]==timedelta(days=1) and a["zone"]==b["zone"]]
    return {"pairs":len(shifts), "median_shift_min":median(shifts) if shifts else None,
            "shifts_ge_120_min":sum(v>=120 for v in shifts),
            "median_clock":_hhmm(_center([p[field] for p in points]))}


def _samples(store, as_of, days):
    end = date.fromisoformat(as_of)
    first = (end-timedelta(days=days-1)).isoformat()
    meta = [m for m in store.wellness_provenance() if first<=m["date"]<=as_of]
    meta.sort(key=lambda m:m["date"])
    key = None
    for m in reversed(meta):
        source = m["selected_sources"].get("sleep_hours")
        current = m["sources"].get(source) or {}
        if 0 < (_num(current.get("sleep_hours")) or 0) <= 24:
            m_latest = m["date"]
            key = source,current.get("device")
            break
    if not key:
        return [],None
    source,device = key
    intervals = store.records("sleep_episode")
    for batch in store.records("source_sync"):
        if batch.get("id")=="mifitness":
            intervals.extend(episodes(batch))
    timing = {r["date"]:r for r in intervals if (r["source"],r["device"])==key and first<=r["date"]<=as_of}
    data = []
    for m in meta:
        stamp = m["date"]
        sample = m["sources"].get(source) or {}
        hours = _num(sample.get("sleep_hours"))
        if not device and stamp!=m_latest:
            continue
        if hours is None or sample.get("device")!=device or not 0<hours<=24:
            continue
        row = {"day":date.fromisoformat(stamp),"hours":hours,"zone":None}
        item = timing.get(stamp)
        if item:
            start,end_at = datetime.fromisoformat(item["start"]),datetime.fromisoformat(item["end"])
            span = (end_at-start).total_seconds()/3600
            if (span+.025>=hours and start.utcoffset()==end_at.utcoffset()
                    and sample.get("bedtime") in (None,start.strftime("%H:%M"))):
                row.update(start=_clock(start),wake=_clock(end_at),midpoint=_clock(start+(end_at-start)/2),
                           zone=item["timezone"],start_at=start.isoformat(),end_at=end_at.isoformat())
        elif sample.get("bedtime"):
            row["start"] = _clock(datetime.strptime(sample["bedtime"],"%H:%M"))
        data.append(row)
    return data,{"source":source,"device":device}


def build(store, as_of, target=None, days=28):
    end = date.fromisoformat(as_of)
    ref = target or REFERENCE_HOURS
    rows,series = _samples(store,as_of,days)
    week = [r for r in rows if (end-r["day"]).days < 7]
    recent = [r for r in rows if (end-r["day"]).days < 3]
    timing = {field:_timing(rows,field) for field in ("start","wake","midpoint")}
    base = [r["midpoint"] for r in rows if "midpoint" in r and 3 <= (end-r["day"]).days < 10]
    center = _center(base) if len(base)>=4 else None
    fresh = bool(recent and recent[-1]["day"]==end)
    drift = [r for r in recent if center is not None and "midpoint" in r and abs(_shift(center,r["midpoint"]))>=90]
    short = [r for r in recent if r["hours"]<=ref-1]
    # A lone short night and its rebound can create two large clock shifts.
    # Count distinct short nights, not transitions. Clock drift never votes for a weekly cut.
    sustained = bool(fresh and recent[-1]["hours"]<ref and
                     ((len(short)>=2 and recent[-1] in short) or
                      (len(recent)==3 and all(r["hours"]<ref for r in recent)
                       and sum(ref-r["hours"] for r in recent)>=2)))
    rebound = [b["day"].isoformat() for a,b in zip(rows,rows[1:]) if b["day"]-a["day"]==timedelta(days=1)
               and a["hours"]<=ref-1 and b["hours"]>=ref+1]
    output = {"version":VERSION,"as_of":as_of,"series":series,"days":days,"observed":len(rows),
              "current":fresh,"reference_hours":ref,"reference_basis":"user" if target else "adult_screen",
              "mean_hours":round(mean(r["hours"] for r in rows),2) if rows else None,
              "below_reference_nights":sum(r["hours"]<ref for r in rows),
              "week":{"observed":len(week),"shortfall_hours":round(sum(max(0,ref-r["hours"]) for r in week),2) if week else None,
                      "below_reference_nights":sum(r["hours"]<ref for r in week)},
              "timing":timing,"recent_midpoint_shift_dates":[r["day"].isoformat() for r in drift],
              "short_then_long_dates":rebound,"persistent_short":sustained,
              "recent_short_dates":[r["day"].isoformat() for r in short],
              "today_short":bool(fresh and recent[-1] in short),
              "nights":[{"date":r["day"].isoformat(),"hours":r["hours"],"start":r.get("start_at"),"end":r.get("end_at"),
                         "midpoint":_hhmm(r.get("midpoint"))} for r in rows],
              "basis":"One source/device, main sleep by wake date. Shortfall sums positive differences only. Timing is a clock proxy, not a circadian phase measurement."}
    return output


def describe(rhythm):
    if not rhythm or not rhythm.get("observed"):
        return []
    week,mid = rhythm["week"],rhythm["timing"]["midpoint"]
    ref = rhythm["reference_hours"]
    lines = [f"近 {rhythm['days']} 天有 {rhythm['observed']} 晚记录，平均 {rhythm['mean_hours']:g} 小时。"]
    if week["observed"]:
        lines.append(f"近 7 天记录 {week['observed']} 晚，其中 {week['below_reference_nights']} 晚少于 {ref:g} 小时，"
                     f"这几晚距参考值合计差 {week['shortfall_hours']:g} 小时。")
    if rhythm["short_then_long_dates"]:
        lines.append(f"短睡后次晚睡得较长的情况出现了 {len(rhythm['short_then_long_dates'])} 次。")
    if mid["pairs"]>=3:
        lines.append(f"相邻 {mid['pairs']} 对记录中，睡眠中点变动中位数 {mid['median_shift_min']:g} 分钟，"
                     f"其中 {mid['shifts_ge_120_min']} 次达到 2 小时。")
    wake = rhythm["timing"]["wake"]
    if wake["pairs"]>=3:
        lines.append(f"起床时间变动中位数 {wake['median_shift_min']:g} 分钟。")
    if not rhythm["current"]:
        lines.append("今天尚无主睡眠记录。")
    elif rhythm["persistent_short"]:
        lines.append("最近连续或反复短睡，先留足睡眠时间，质量课前结合体感与热身复核。")
    elif rhythm["today_short"]:
        lines.append("昨晚偏短，开练时复核体感，单晚波动不触发整周减量。")
    elif mid["pairs"]>=6 and mid["median_shift_min"]>=60:
        lines.append("本周先把起床时间尽量固定，提前留足睡眠时间。")
    return lines
