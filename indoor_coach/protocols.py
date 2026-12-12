"""Explicit workout templates and validated, reusable planning preferences."""
from datetime import date

PROTOCOLS_VERSION = "protocols-6"
GOAL_TYPES = ("general", "ftp", "endurance", "event", "weight")
PROTOCOLS = {
    "auto": {"label": "auto", "description": "按训练与恢复证据选择课型及剂量", "kind": None,
             "note": "可保留较小剂量质量课；个别健康指标缺测不等于恢复异常。"},
    "conservative": {"label": "conservative", "description": "低强度耐力模板", "kind": None,
                     "note": "没有自动推断的质量课；具体时长由可用时间和近期记录约束。"},
    "short_intervals": {"label": "short_intervals", "description": "一次 4×4 分钟近阈值课，其余轻松", "kind": "quality",
                        "note": "95–105% FTP 的短阈值间歇，不称为 VO2max 课或极化分布。"},
    "sweet_spot": {"label": "sweet_spot", "description": "一次 3×8 分钟亚阈值课，其余轻松", "kind": "tempo",
                   "note": "88–92% FTP；不是生理高强度区或金字塔分布的证明。"},
    "threshold": {"label": "threshold", "description": "一次 3×12 分钟阈值课，其余轻松", "kind": "threshold",
                  "note": "95–102% FTP；需要足够历史和当日证据，目标日期不会自动启用。"},
}


def validate_goal(goal):
    from .store import valid_date, number
    if not isinstance(goal, dict):
        raise ValueError("goal must be an object")
    fields = {"type", "sleep_target_hours", "target_date", "weekly_hours", "weekly_sessions", "target_wkg", "target_ftp_w", "note",
              "availability", "max_session_minutes", "max_weekly_increase_pct", "preferred_protocol"}
    if set(goal)-fields:
        raise ValueError("unsupported goal fields")
    if goal.get("type", "ftp") not in GOAL_TYPES:
        raise ValueError("invalid goal type")
    if goal.get("target_date") is not None:
        valid_date(goal["target_date"])
    for key, lo, hi in (("sleep_target_hours", 6, 12), ("weekly_hours", 0.25, 40), ("target_wkg", 1, 15), ("target_ftp_w", 30, 700),
                        ("max_weekly_increase_pct", 0, 20)):
        if goal.get(key) is not None:
            number(goal[key], lo, hi, key)
    for key, lo, hi in (("weekly_sessions", 1, 7), ("max_session_minutes", 20, 300)):
        if goal.get(key) is not None and (type(goal[key]) is not int or not lo <= goal[key] <= hi):
            raise ValueError(f"{key} must be an integer in {lo}..{hi}")
    availability = goal.get("availability")
    if availability is not None:
        if not isinstance(availability, dict) or set(availability)-set("1234567"):
            raise ValueError("availability must map ISO weekday strings 1..7 to minutes; omitted weekdays are unavailable")
        for value in availability.values():
            if type(value) is not int or not 0 <= value <= 300:
                raise ValueError("availability minutes must be integers in 0..300")
    if goal.get("preferred_protocol") is not None and goal["preferred_protocol"] not in PROTOCOLS:
        raise ValueError("unknown preferred_protocol")
    if goal.get("note") is not None and (not isinstance(goal["note"], str) or len(goal["note"]) > 500):
        raise ValueError("invalid note")
    return {"type": "ftp", **{k: v for k, v in goal.items() if v is not None}}


def training_objective(goal, ftp, power_to_weight=None):
    """One power-first objective; individual targets never manufacture capacity."""
    goal = goal or {}
    weight_info = power_to_weight or {}
    weight = weight_info.get("weight_kg")
    wkg = ftp/weight if ftp is not None and weight is not None else None

    def metric(current, target, digits):
        return {"current": round(current, digits) if current is not None else None,
                "target": target,
                "gap": round(target-current, digits) if current is not None and target is not None else None}

    equivalent = None
    if weight is not None and goal.get("target_wkg") is not None:
        watts = goal["target_wkg"]*weight
        equivalent = {"ftp_w": round(watts, 1),
                      "gap_w": round(watts-ftp, 1) if ftp is not None else None,
                      "assumption": "unchanged_recorded_weight"}
    return {"direction": "sustainable_power", "label": "提升可持续骑行功率与功体比",
            "primary_metric": "ftp_w", "weight_strategy": "power_first",
            "ftp": metric(ftp, goal.get("target_ftp_w"), 1),
            "power_to_weight": metric(wkg, goal.get("target_wkg"), 2),
            "weight_kg": weight, "weight_observed_at": weight_info.get("weight_observed_at"),
            "weight_source": weight_info.get("weight_source"),
            "wkg_target_at_current_weight": equivalent,
            "target_date": goal.get("target_date"),
            "basis": "Configured FTP is a training reference, not a new fitness test. Targets do not prescribe intensity, weight loss or a completion forecast."}


def phase_for(goal, as_of):
    target = (goal or {}).get("target_date")
    delta = (date.fromisoformat(target)-date.fromisoformat(as_of)).days if target else None
    return {"phase": None, "weeks_to_target": round(delta/7, 2) if delta is not None else None,
            "target_status": "expired" if delta is not None and delta < 0 else "upcoming" if delta is not None else "unset",
            "protocol": "auto", "basis": "calendar_is_context_only" if target else "no_target_date"}


def resolve(goal=None, protocol=None, as_of=None):
    context = phase_for(goal, as_of)
    chosen = protocol or (goal or {}).get("preferred_protocol") or "auto"
    if chosen not in PROTOCOLS:
        raise ValueError("unknown protocol: " + str(chosen))
    return {**context, "protocol": chosen,
            "basis": "explicit_request" if protocol else "saved_preference" if (goal or {}).get("preferred_protocol") else "automatic_default"}


def protocol_summary(name, dose=None, progression_level=0):
    result = {k: v for k, v in PROTOCOLS[name].items() if k != "kind"} | {"version": PROTOCOLS_VERSION}
    if dose == "entry":
        result["description"] = {"sweet_spot": "一次 2×8 分钟甜点课，其余低强度",
                                 "threshold": "一次 2×8 分钟阈值课，其余低强度",
                                 "short_intervals": "一次 3×4 分钟近阈值课，其余低强度"}[name]
    if progression_level and PROTOCOLS[name]["kind"]:
        reps = (3 if name == "short_intervals" else 2) if dose == "entry" else (4 if name == "short_intervals" else 3)
        base_minutes = 4 if name == "short_intervals" else 12 if name == "threshold" and dose != "entry" else 8
        minutes = base_minutes+progression_level*(1 if name == "short_intervals" else 2)
        label = {"sweet_spot":"甜点", "threshold":"阈值", "short_intervals":"近阈值"}[name]
        result["description"] = f"一次 {reps}×{minutes} 分钟{label}课，其余低强度"
    result["progression_level"] = progression_level
    result["dose"] = dose
    return result
