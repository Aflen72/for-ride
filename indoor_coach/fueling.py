"""Per-session fuel support. Suggested intake is never recorded as consumed."""
from .metrics import _num

SOURCE = "https://www.ausport.gov.au/ais/nutrition/supplements/group_a/sports-foods2/sports-drink"
QUALITY = {"quality","threshold","tempo"}


def session(day, kind, minutes, event_id=None):
    duration = _num(minutes)
    if kind in ("rest","other_sport") or not duration or duration<=0:
        return None
    hard = kind in QUALITY
    before = ("开练前确认已进食，离上顿饭较久时补一份熟悉的碳水小食。" if hard or duration>=75
              else "正常进餐，备好水。")
    rate = None
    total = None
    if duration < 45:
        during = "通常无需专门补糖。"
    elif duration <= 75 and hard:
        during = "工作段之间可小口喝含糖饮料，无需硬凑每小时克数。"
    elif duration < 60:
        during = "以补水为主，按饥饿感决定是否补充少量碳水。"
    else:
        rate = [30,60]
        total = [round(x*duration/60,1) for x in rate]
        during = (f"碳水每小时 30–60 克，全程约 {total[0]:g}–{total[1]:g} 克。"
                  "耐力骑可从低端试起，每 20 分钟约 10 克，按耐受调整。" if not hard else
                  f"碳水每小时 30–60 克，全程约 {total[0]:g}–{total[1]:g} 克，从前段开始分次补充。")
        if duration>150:
            during += "这是长骑起步范围，更高摄入量先在训练中分次试用，按胃肠耐受调整。"
    return {"date":day,"kind":kind,"event_id":event_id,"minutes":duration,
            "carbs_g_per_hour":rate,"carbs_g_total":total,"before":before,"during":during,
            "fluid":"随手备水，结合口渴、出汗和室温分次喝，室内注意通风。",
            "after":"骑后下一餐安排主食和蛋白质，并补充水分。",
            "basis":SOURCE}


def for_course(course):
    if course["action"] in ("outside_scope","rest","review_completed"):
        return None
    profile = course.get("suggested_workout") or course["profile"]
    if course["action"]=="easy" and not course.get("suggested_workout"):
        return None
    return session(course["date"],profile["kind"],profile.get("duration_minutes"),course["event_id"])


def for_week(week, guidance):
    fixed = {c["event_id"]:c for c in (guidance or {}).get("courses", [])}
    advice = []
    for w in week:
        if w.get("fixed"):
            for e in w["events"]:
                if not e["cycling"]:
                    continue
                course = fixed.get(e["event_id"])
                item = (for_course(course) if course else
                        session(w["date"],e["kind"],e["duration_minutes"],e["event_id"]))
                if item:
                    advice.append(item)
        else:
            item = session(w["date"],w["kind"],w["duration_minutes"])
            if item:
                advice.append(item)
    return advice


def compact(rows):
    return [{k:r[k] for k in ("date","kind","event_id","minutes","during","carbs_g_total")} for r in rows]


def human(rows):
    if not rows:
        return []
    lines = ["", "**骑行补给**"]
    seen = set()
    for r in rows:
        if r["before"] not in seen:
            lines.append(r["before"])
            seen.add(r["before"])
    for r in rows:
        lines.append(f"- {r['date']}（{r['minutes']:g} 分钟）{r['during']}")
    lines.append(rows[0]["fluid"]+rows[0]["after"])
    return lines
