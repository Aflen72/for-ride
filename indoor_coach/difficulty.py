"""Review reported difficulty and measured deviations without awarding course credit."""
from datetime import date
from statistics import median
from .metrics import _num

REPORT = ("pre_ride_meal","during_carbs_g","during_fluids_ml","sports_drink","hunger","thirst",
          "leg_fatigue","heat","gi_discomfort","limiter","difficulty","rpe","work_completed")
LIMIT = {"equipment":"设备故障","time":"时间不足","illness":"生病","pain":"疼痛","fatigue":"疲劳"}


def _history(store, as_of):
    # Selected values anchor the ride day. Earlier manual overrides do not
    # delete measurements of the same series on other days.
    points = {}
    for m in store.wellness_provenance():
        if m["date"]>as_of:
            continue
        for source,sample in m["sources"].items():
            for key in ("sleep_hours","hrv_ms","resting_hr_bpm"):
                method = sample.get("hrv_type") if key=="hrv_ms" else key
                value = _num(sample.get(key))
                if value and method and sample.get("device"):
                    series = (key,source,sample["device"],method)
                    points.setdefault(series,[]).append((date.fromisoformat(m["date"]),value))
    return points


def _context(ride, health, rides, nights):
    day = date.fromisoformat(ride["date"])
    prev = [x for x in rides if 1 <= (day-date.fromisoformat(x["date"])).days <= 3]
    values = {}
    night = nights.get(ride["date"]) or {}
    # Wearable main sleep must actually end before the ride when local clocks are known.
    wake = night.get("end")
    starts = ride.get("start_local")
    if not (wake and starts and wake[:19] > starts[:19]):
        for key,row in ride.get("wake",{}).items():
            history = [v for stamp,v in health.get((key,*row["series"]),[]) if 1 <= (day-stamp).days <= 14]
            base = round(median(history),2) if len(history)>=5 else None
            values[key] = {**row,"prior_14d_median":base,"n":len(history),
                           "delta":round(row["value"]-base,2) if base is not None else None}
    return {"wake_day":values, "prior_3d_recorded_minutes":round(sum(x["duration_s"] for x in prev)/60,1) if prev else None,
            "prior_3d_rides":len(prev)}


def _efforts(execution):
    blocks = [b for b in execution.get("blocks",[]) if b["label"]=="effort"]
    if not blocks or execution.get("status") not in ("on_target","off_target") or any(
            b["coverage"]<.9 or b.get("mean_power_w") is None or not b.get("target_w") for b in blocks):
        return []
    return [{"minutes":(b["end_s"]-b["start_s"])/60,"target_w":b["target_w"],
             "watts":b["mean_power_w"],"hr_bpm":b.get("mean_hr_bpm"),"status":b["status"]} for b in blocks]


def _compare(blocks, previous, stamp):
    if not blocks or any(b["minutes"]!=blocks[0]["minutes"] or b["target_w"]!=blocks[0]["target_w"] for b in blocks):
        return {}
    a, z = blocks[0]["watts"], blocks[-1]["watts"]
    out = {"reps":len(blocks),"minutes":blocks[0]["minutes"],"target_w":blocks[0]["target_w"],
           "last_vs_first_pct":round(100*(z/a-1),1) if len(blocks)>1 and a>0 else None}
    for day,earlier in reversed(previous):
        if (day<stamp and len(earlier)==len(blocks) and all(
                b["minutes"]==out["minutes"] and b["target_w"]==earlier[0]["target_w"] for b in earlier)):
            ref = earlier[0]["target_w"]
            out["prior_verified"] = {"date":day,"target_w":ref,
                                     "watts":[b["watts"] for b in earlier]}
            out["higher_target"] = out["target_w"][0]>ref[1]
            break
    return out


def _interpret(outcome, fb, blocks, compare):
    limiter = fb.get("limiter")
    if limiter in LIMIT:
        action = {"equipment":"先排查设备，再复测原课。","time":"调整可用时段，下次保留核心工作段。",
                  "pain":"先暂停引起疼痛的训练。","illness":"恢复后再安排质量课。",
                  "fatigue":"下一次热身先检查疲劳是否缓解。"}
        return "reported_"+limiter,"本人反馈"+LIMIT[limiter]+"。",action[limiter]
    if outcome in ("substituted","reported_substituted"):
        why = "原课体感偏难，主动改骑。" if fb.get("difficulty")=="too_hard" else "主动换课。"
        return "substitution",why+"替代骑行单独计入负荷。","下次按近期已完成的剂量起步，首组后复核体感。"
    if fb.get("work_completed") in ("none","partial"):
        return "reported_incomplete","本人反馈工作段没有做完。","下次保持已完成的剂量，记录从哪一组开始吃力。"
    if blocks and any(b["status"]=="off_target" for b in blocks):
        fade = (compare.get("last_vs_first_pct") or 0)<=-5 and blocks[-1]["watts"]<blocks[-1]["target_w"][0]
        if fade:
            return ("higher_target_fade" if compare.get("higher_target") else "late_fade",
                    ("目标功率上调，末组输出下降。" if compare.get("higher_target") else "末组输出下降。"),
                    "先稳定完成上次验证过的功率，再尝试加瓦。" if compare.get("prior_verified")
                    else "下一次首组贴近目标下沿，检查末组能否稳住。")
        if all(b["watts"]>b["target_w"][1] for b in blocks):
            return "above_target","各组平均功率均高于目标。","优先控制配速，避免提前加码。"
        return "off_target","工作段偏离目标。","先核对目标和各组配速，再决定是否进阶。"
    if fb.get("difficulty")=="too_hard" or fb.get("leg_fatigue"):
        return "reported_difficulty","本人反馈训练吃力。","检查下一次同功率下的体感。"
    if any(fb.get(k) for k in ("hunger","heat","thirst","gi_discomfort")):
        return "reported_discomfort","有明确的不适反馈。","下次观察相同负荷下是否再次出现。"
    return None


def _support(fb):
    notes = []
    if fb.get("pre_ride_meal") in ("fasted","missed_meal") or fb.get("hunger"):
        notes.append("有空腹、漏餐或饥饿反馈，下次同类课前先安排进食，比较体感。")
    if fb.get("heat") or fb.get("thirst"):
        notes.append("下次改善通风，备水分次喝。")
    if fb.get("gi_discomfort"):
        notes.append("下次用熟悉的食物，减少单次补给量。")
    if fb.get("during_carbs_g") is not None:
        notes.append(f"记录骑中碳水 {fb['during_carbs_g']:g} 克。")
    if fb.get("during_fluids_ml") is not None:
        notes.append(f"记录骑中饮水 {fb['during_fluids_ml']:g} 毫升。")
    if fb.get("rpe") is not None:
        notes.append(f"整节 RPE {fb['rpe']:g}。")
    return notes


def build(store, analysis, as_of):
    rides = analysis["ride_history"]["rides"]
    known = {s["session_id"]:s for s in analysis["course_execution"]["sessions"] if s.get("activity_id")}
    health = _history(store,as_of)
    nights = {n["date"]:n for n in analysis["sleep_rhythm"]["nights"]}
    events, previous = [], []
    for r in rides:
        fb = r["feedback"]
        s = known.get(r["link"].get("session_id"),{})
        execution = (s.get("interval_execution") if s.get("activity_id")==r["id"] else r.get("local_execution")) or {}
        substitute = r["outcome"] in ("substituted","reported_substituted")
        blocks = [] if substitute else _efforts(execution)
        comparison = _compare(blocks,previous,r["date"])
        result = _interpret(r["outcome"],fb,blocks,comparison)
        if (blocks and execution["status"]=="on_target" and r["outcome"] in ("completed","local_completed")
                and fb.get("work_completed") not in ("none","partial")):
            previous.append((r["date"],blocks))
        if not result:
            continue
        code, finding, action = result
        events.append({"date":r["date"],"activity_id":r["id"],"reason":code,"finding":finding,"action":action,
                       "blocks":blocks,"comparison":comparison,"observations":{k:fb[k] for k in REPORT if k in fb},
                       "support":_support(fb),"context":_context(r,health,rides,nights)})
    return {"events":events[::-1],"count":len(events),
            "coverage":{"rides":len(rides),
                        "during_carbs_g":sum(r["feedback"].get("during_carbs_g") is not None for r in rides),
                        "rpe":sum(r["feedback"].get("rpe") is not None for r in rides)},"basis":"Reported observations and aligned efforts. Wake-day context and prior recorded volume are not causal evidence. Unreported intake stays unknown."}


def _power(target):
    low,high = target
    return f"{low:g}" if low==high else f"{low:g}–{high:g}"


def describe(review):
    lines = []
    for item in review.get("events",[])[:3]:
        c, efforts = item["comparison"],item["blocks"]
        ref = c.get("prior_verified")
        details = ""
        if c:
            details += f"{c['reps']}×{c['minutes']:g} 分钟目标 {_power(c['target_w'])} W，"
        if efforts:
            details += "各组均功率 "+" / ".join(f"{b['watts']:g}" for b in efforts)+" W。"
        if ref:
            details += f"{ref['date']} 同组数和时长已完成 {_power(ref['target_w'])} W。"
        if c.get("last_vs_first_pct") is not None and len(efforts)>1:
            details += f"末组相对首组 {c['last_vs_first_pct']:+g}%。"
        if efforts and all(b["hr_bpm"] is not None for b in efforts):
            details += "各组平均心率 "+" / ".join(f"{b['hr_bpm']:g}" for b in efforts)+" bpm。"
        measures = item["context"]["wake_day"]
        context = []
        for key,label,unit in (("sleep_hours","睡眠","小时"),("hrv_ms","HRV","ms"),("resting_hr_bpm","静息心率","bpm")):
            if key in measures:
                m = measures[key]
                delta = f"（{m['delta']:+g}）" if m["delta"] is not None else ""
                context.append(f"{label} {m['value']:g} {unit}{delta}")
        if context:
            details += "当日"+"，".join(context)+"。"
        if item["context"]["prior_3d_rides"]:
            details += f"此前 3 天有 {item['context']['prior_3d_recorded_minutes']:g} 分钟骑行记录。"
        if item["observations"].get("pre_ride_meal") in ("fasted","missed_meal"):
            details += "留意课前进食。"

        lines.append(item["date"]+" "+item["finding"]+details+item["action"]+"".join(item["support"]))
    if any(m["delta"] is not None for e in review.get("events",[])[:3] for m in e["context"]["wake_day"].values()):
        lines.append("括号内为相对该日之前 14 天同来源、同设备中位数的变化。")
    return lines
