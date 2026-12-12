"""Opt-in bounded tool response projections, never alternate calculation paths."""

from .provenance import classify_source
from . import fueling, icu_calendar, coach_guidance, calendar_plan


def unsafe_activity_context(value):
    """Inspect nested saved evidence, including pre-gate proposal payloads."""
    if isinstance(value, dict):
        if 'source' in value and 'id' in value and 'date' in value and classify_source(value) != 'independent':
            return True
        return any(unsafe_activity_context(v) for v in value.values())
    if isinstance(value, list):
        return any(unsafe_activity_context(v) for v in value)
    return False


def safe_proposal(proposal):
    plan=proposal.get('plan',{})
    legacy=plan.get('rationale',{}).get('recent_activity_context',[])
    if any(not isinstance(row,dict) or classify_source(row) != 'independent' for row in legacy) or unsafe_activity_context(plan):
        return {'id':proposal['id'],'status':proposal['status'],'payload_withheld':True,
                'reason':'Legacy proposal includes unverified/restricted source context; regenerate from current analysis.'}
    return proposal


def review_summary(review):
    evidence=review.get('evidence_workflow', {})
    comparison=evidence.get('comparison', {})
    access=evidence.get('data_access', {})
    compact_access={k:v for k,v in access.items() if k not in ('sync_attempts','rejected_target_ids')}
    for key in ('latest_relevant_attempt','latest_load_window_attempt','latest_unrepaired_partial_attempt'):
        attempt=compact_access.get(key)
        if attempt and 'diagnostics' in attempt:
            compact_access[key]={**attempt, 'diagnostics':{k:v for k,v in attempt['diagnostics'].items() if k!='skipped_activity_ids'}}
    if 'rejected_target_ids' in access:
        compact_access['rejected_target_count']=len(access['rejected_target_ids'])
    return {
        **{k:review[k] for k in ('status','not_a_health_score','recommendation_permission','snapshot_id','scope') if k in review},
        'issues':[{'code':x.get('code'),'evidence':x.get('evidence')} for x in review.get('issues',[])],
        'disclosures':[{'code':x.get('code'),'evidence':x.get('evidence')} for x in review.get('disclosures',[])],
        'usable_reference_metrics':review.get('usable_reference_metrics',[]),
        'evidence':{**{k:evidence[k] for k in ('window','target_selection','target','heart_rate_evidence','excluded_counts','missing_evidence','next_checks','unsupported_claims','capabilities') if k in evidence},
                    'data_access':compact_access,
                    'comparison':{'criteria':comparison.get('criteria'),'count':comparison.get('count',0),
                                  'sample_records':comparison.get('records',[])[:5],
                                  'records_truncated':len(comparison.get('records',[]))>5}},
    }


DIM_LABEL = {
    'sleep_hours': ('睡眠时长', 'h'),
    'hrv_ms': ('HRV', 'ms'),
    'resting_hr_bpm': ('静息心率', 'bpm'),
    'deep_sleep_pct': ('深睡占比', '%'),
    'light_sleep_pct': ('浅睡占比', '%'),
    'bedtime': ('入睡时间', ''),
}


KIND_TEXT = {'endurance': '耐力', 'easy': '轻松', 'rest': '休息', 'recovery': '恢复',
             'quality': '质量课', 'tempo': '甜点课', 'threshold': '阈值课'}
LABEL_TEXT = {'warmup': '热身', 'steady': '稳态', 'cooldown': '冷身',
              'effort': '训练组', 'recovery': '组间恢复'}


def _num(value, digits=1):
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return "—" if value is None else str(value)


def _human_objective(objective):
    if not objective:
        return []
    parts=[]
    for key,label,unit in (("ftp","FTP","W"),("power_to_weight","功体比","W/kg")):
        metric=objective[key]
        if metric["current"] is not None:
            text=f"{label} {metric['current']:g} {unit}"
        else:
            text=f"{label} 暂不可计算"
        if metric["target"] is not None:
            text+=f" → 目标 {metric['target']:g} {unit}"
        parts.append(text)
    text="**功率目标**："+"；".join(parts)+"。"
    equivalent=objective.get("wkg_target_at_current_weight")
    if equivalent:
        text+=f" 按记录体重 {objective['weight_kg']:g} kg，目标对应 {equivalent['ftp_w']:g} W。"
    if objective["ftp"]["target"] is None and objective["power_to_weight"]["target"] is None:
        text+=" 尚未设置数值目标，先稳步提高持续输出。"
    return [text]


def human_analysis(result):
    lines=[f"# 训练与恢复报告 · {result.get('requested_as_of') or result.get('as_of','?')}", ""]
    guidance=result.get("coach_guidance")
    lines.extend(coach_guidance.human(guidance))
    lines.extend(fueling.human((guidance or {}).get('course_fueling',[])))
    if not guidance:
        lines.extend(_human_recovery(result.get("recovery_assessment")))
        lines.extend(icu_calendar.human(result.get("icu_calendar")))
    lines.extend(_human_objective(result.get("training_objective")))
    load=result.get("load") or {}
    window=load.get("load_window") or {}
    lines.append(f"**近期训练**：{window.get('oldest','近七天')} 至 {window.get('newest',result.get('as_of',''))}，"
                 f"已记录 {_num(load.get('known_minutes'))} 分钟，估算 {_num(load.get('estimated_tss_known_only'))} TSS。")
    activities=result.get("activities") or []
    if activities:
        lines.extend(["", "| 日期 | 骑行时长 | 平均功率 | NP |", "|---|---:|---:|---:|"])
        for a in activities[-5:]:
            lines.append(f"| {a['date']} | {_num(a.get('duration_minutes'))} 分钟 | {_num(a.get('avg_power_w'),0)} W | {_num(a.get('normalized_power_w'),0)} W |")
    if result.get("data_date"):
        lines.append(f"数据日期：恢复记录截至 {result['data_date']}；训练统计截至 {result.get('requested_as_of')}。")
    lines.extend(["", "**恢复指标**", "", "| 指标 | 当前记录 | 近期均值 | 基线来源 |", "|---|---:|---:|---|"])
    dims=result.get("dimensions") or {}
    for field,label,unit in (("sleep_hours","睡眠","小时"),("hrv_ms","HRV","ms"),("resting_hr_bpm","静息心率","bpm")):
        row=dims.get(field) or {}
        current=row.get("current")
        ref=row.get("reference") or {}
        latest=row.get("latest_observation")
        now=f"{_num(current,2)} {unit}" if current is not None else f"当前缺测（最近 {latest['date']}，滞后 {latest['age_days']} 天）" if latest else "当前缺测"
        history=ref.get("history_sample_count",0)
        reference=f"{_num(ref.get('mean'),2)} {unit}（{ref.get('sample_count',0)} 天）" if ref.get("mean") is not None else f"历史 {history} 天，待当日值匹配" if history else "待积累"
        series=ref.get("series") or {}
        source_names={"manual":"手动记录","mifitness_local":"小米本地记录","mifitness_cloud":"小米云端","icu":"Intervals.icu"}
        origin=source_names.get(series.get("source"),series.get("source","—"))
        if series.get("device"): origin+=" / "+series["device"]
        if field=="hrv_ms" and series.get("measurement_type"): origin+=" / "+series["measurement_type"]
        lines.append(f"| {label} | {now} | {reference} | {origin} |")
    if guidance:
        lines.extend(_human_recovery(result.get("recovery_assessment")))
    gaps=[]
    quality=(guidance or {}).get("quality_assessment") or {}
    recovery=quality.get("recovery") or {}
    conflicts=recovery.get("conflicted_current_fields") or []
    if conflicts:
        gaps.append("当前"+"、".join(DIM_LABEL[k][0] for k in conflicts)+"存在来源冲突，需要核对本次读数")
    if load.get("incomplete_due_to_partial_sync"):
        gaps.append("活动同步有缺项，以上是已读取训练量")
    if result.get("data_age_days",0)>0:
        gaps.append("补充今天的睡眠或体感后再确定质量课")
    elif (result.get("recovery_assessment") or {}).get("state")=="insufficient_current":
        gaps.append("补充今天是否恢复、是否有不适")
    calendar=result.get("icu_calendar") or {}
    if calendar and calendar.get("status")!="success":
        gaps.append("重新读取 ICU 日历，以核对当前课程安排")
    if gaps:
        lines.append("**需要补充**："+"；".join(gaps)+"。")
    return '\n'.join(lines)


def _human_recovery(decision):
    if not decision:
        return []
    labels={
        "no_current_concern":"当前恢复支持按计划训练。",
        "isolated_signal":"当前是孤立波动，本周训练量维持。",
        "acute_concern":"今天先轻松骑，明天重新判断质量课。",
        "persistent_subjective":"疲劳反馈持续，先将本周剩余预算调整至 85%，质量课暂缓。",
        "persistent_corroboration":"多日恢复信号一致偏差，先将本周剩余预算调整至 75%，质量课暂缓。",
        "symptoms":"已报告身体不适，今天休息，先处理症状。",
        "insufficient_current":"当前恢复记录缺失，开练前补充今天的体感。"}
    return ["**恢复判断**："+labels[decision["state"]]]


def human_plan(proposal):
    plan=proposal.get("plan") or {}
    if not plan:
        return proposal.get("next_step","暂无可执行课程，请先补充训练记录。")
    if plan.get("calendar_commitments"):
        lines = [calendar_plan.human(plan)]
        lines.extend(_human_recovery(plan.get("recovery_assessment")))
        lines.extend(_human_objective(plan.get("training_objective")))
        return "\n".join(lines)
    week=plan.get("week_plan") or []
    active=[w for w in week if w.get("kind")!="rest"]
    nxt=active[0] if active else plan.get("next_workout") or {}
    lines=["# 训练草案",""]
    if nxt and nxt.get("kind")!="rest":
        lines.append(f"**建议**：下一次 {nxt['date']} 做 {KIND_TEXT.get(nxt['kind'],nxt['kind'])}，共 {nxt['duration_minutes']} 分钟。")
    else:
        lines.append("**建议**：先休息，下一次复盘后安排训练。")
    if plan.get("training_focus"):
        lines.append("**本周重点**："+plan["training_focus"])
    lines.extend(_human_recovery(plan.get("recovery_assessment")))
    if plan.get("downgraded_reason"):
        lines.append("**质量课已调整**：本轮采用较小剂量，完成后依据实际表现继续进阶。" if plan.get("quality_work_minutes")
                     else "**质量课安排**：本轮先完成轻松和耐力训练。")
    if nxt.get("steps"):
        lines.extend(["", "| 段落 | 时长 | 功率 |", "|---|---:|---:|"])
        for step in nxt["steps"]:
            power=step.get("power_w")
            text=f"{power[0]}–{power[1]} W" if power else "轻松、能交谈的体感"
            lines.append(f"| {LABEL_TEXT.get(step['label'],step['label'])} | {step['duration_minutes']} 分钟 | {text} |")
        lines.append("执行要点：各组输出保持稳定；热身明显比平时吃力时改轻松骑，持续掉功率时结束间歇。")
    if week:
        lines.extend(["", "| 日期 | 课程 | 时长 |", "|---|---|---:|"])
        for w in week:
            lines.append(f"| {w['date']} | {KIND_TEXT.get(w['kind'],w['kind'])} | {w['duration_minutes']} 分钟 |")
    limits=plan.get("planning_limits") or {}
    volume=limits.get("volume_evidence") or {}
    if plan.get("planned_minutes") is not None:
        lines.append(f"**周安排**：{plan['planned_minutes']} 分钟，其中质量工作段 {plan.get('quality_work_minutes',0)} 分钟。")
    if volume.get("reference_minutes") is not None:
        window=volume.get("reference_window") or {}
        lines.append(f"时长依据：{window.get('start')} 至 {window.get('end')} 已记录 {_num(volume['reference_minutes'])} 分钟。")
    if volume.get("coverage")=="incomplete":
        lines.append("记录尚未覆盖全周，按已完成时长安排本轮。")
    adjustment=plan.get("coaching_adjustment") or {}
    if adjustment.get("applied_decision"):
        labels={"progress":"已落实进阶，增加工作段时长","repeat":"保持已完成剂量","regress":"依据完成反馈减小剂量",
                "adjust_to_constraints":"受本次时间或负荷预算约束，调整执行剂量","withheld":"本轮暂缓质量课"}
        lines.append("**进阶执行**："+labels[adjustment["applied_decision"]]+"。")
    if limits.get("availability_confirmed") is False:
        lines.append("日期按默认可用时间试排；实际有冲突时调整训练日。")
    if plan.get("unmet_target_minutes"):
        lines.append(f"本轮比周时间预算少安排 {plan['unmet_target_minutes']} 分钟，先完成当前剂量。")
    if limits.get("cap_basis")=="no_measured_history_starter":
        lines.append("先用短课建立连续训练记录，再逐步增加时长。")
    lines.extend(_human_objective(plan.get("training_objective")))
    lines.append("课后记录完成情况、RPE 和次日恢复，作为下次调整依据。")
    lines.extend(fueling.human(plan.get('fueling',[])))
    return '\n'.join(lines)


def human(name, result):
    if name in ('analyze', 'prepare_analysis'):
        return {'format': 'markdown', 'text': human_analysis(result)}
    if name in ('propose_plan', 'get_proposal'):
        return {'format': 'markdown', 'text': human_plan(result)}
    if name == 'list_proposals':
        items = result if isinstance(result, list) else result.get('items', [])
        lines = ["# 训练草案列表", ""]
        if not items:
            lines.append("暂无草案。")
        for item in items:
            plan = item.get('plan') or {}
            nxt = plan.get('next_workout') or {}
            lines.append(f"- `{item.get('id', '')[:12]}` · {nxt.get('date', '?')} · {nxt.get('kind', '?')} · {nxt.get('duration_minutes', '?')} 分钟")
        return {'format': 'markdown', 'text': '\n'.join(lines)}
    return {'format': 'markdown', 'text': f"```json\n{result}\n```"}


def proposal_summary(proposal):
    if proposal.get('payload_withheld'): return proposal
    p=proposal.get('plan')
    result={k:v for k,v in proposal.items() if k not in ('plan','data_review')}
    if not p:
        result['plan']=p
        if 'data_review' in proposal: result['data_review']=review_summary(proposal['data_review'])
        return result
    result['plan']={k:p[k] for k in ('state','requires_confirmation','execution_supported','rule_version','ftp_basis','next_workout','limitations','protocol','protocol_basis','planned_minutes','weekly_target_minutes','sessions','unmet_target_minutes','unmet_sessions','planning_limits','constraint_reasons','downgraded_reason','planned_tss_proxy_range','quality_work_minutes','quality_assessment','planned_intensity','coaching_adjustment','recovery_assessment','training_objective','training_focus') if k in p}
    result['plan']['icu_calendar']=icu_calendar.compact(p.get('icu_calendar'))
    result['plan']['fueling']=fueling.compact(p.get('fueling',[]))
    week=p.get('week_plan',[])
    result['plan']['week_overview']=[{k:w[k] for k in ('date','kind','duration_minutes') if k in w} for w in week]
    if p.get('calendar_commitments'):
        result['plan']['calendar_commitments']=p['calendar_commitments']
        result['plan']['schedule']=calendar_plan.compact(p)
    if 'data_review' in p: result['data_review']=review_summary(p['data_review'])
    result['detail_available']='get_proposal(detail="full")'
    return result


def project(name,result,detail):
    if name=='get_icu_workouts':
        if detail=='human': return {'format':'markdown','text':'\n'.join(icu_calendar.human(result,include_steps=True))}
        if detail=='summary': return icu_calendar.compact(result)
        return result
    if isinstance(result,dict) and result.get('status') in ('existing_icu_workouts','calendar_incomplete'):
        if detail=='human':
            lines=coach_guidance.human(result.get('coach_guidance'))
            if result["status"]=="calendar_incomplete":
                lines.insert(0,result["next_step"])
            lines.extend(_human_objective(result.get('training_objective')))
            if not result.get('coach_guidance'):
                lines.extend(icu_calendar.human(result['icu_calendar'],include_steps=True))
                lines.extend(_human_recovery(result.get('recovery_assessment')))
            return {'format':'markdown','text':'\n'.join(lines)}
        if detail=='summary': return {**result,'icu_calendar':icu_calendar.compact(result['icu_calendar'])}
        return result
    if name in ('daily_coach','coach_review') and detail=='summary':
        from .daily import summary
        return summary(result)
    if name=='daily_coach' and detail=='human':
        from .daily import human as daily_human
        return daily_human(result)
    if name=='coach_review' and detail=='human':
        from .coaching import human as coach_human
        from .daily import append_schedule
        return append_schedule(coach_human(result),result)
    if name=='update_coaching' and result.get('plan'):
        if detail=='human': return {'format':'markdown','text':human_plan(result)}
        if detail=='summary': return proposal_summary(result)
    if detail=='full': return result
    if detail=='human': return human(name,result)
    if name in ('analyze','prepare_analysis'):
        keys=('schema_version','as_of','rule_version','ftp_w','ftp_updated','ftp_resolution','ftp_source','ftp_basis','load_ftp_basis','load','coverage','caution_flags','warnings','limitations','power_to_weight','training_objective','coach_guidance','protocol_version','requested_as_of','data_date','data_age_days','recovery_assessment','recovery_trends','subjective_history','subjective_recovery','sleep_rhythm','difficulty_review','training_response','course_execution','course_stream_sync')
        out={k:result[k] for k in keys if k in result}
        out['icu_calendar']=icu_calendar.compact(result.get('icu_calendar'))
        out['detail']='summary'
        out['dimensions']={k:{'current':v.get('current'),'status':v.get('status'),'delta':v.get('delta'),
                              'latest_observation':v.get('latest_observation'),
                              'reference':{f:v.get('reference',{}).get(f) for f in ('mean','sample_count','source','history_sample_count','comparison_status','selection_basis','series','sample_dates')}} for k,v in result.get('dimensions',{}).items()}
        out['data_review']=review_summary(result.get('data_review',{}))
        out['activity_count']=len(result.get('activities',[]))
        out['activity_details_available']='Repeat this tool with detail="full"; do not repeat refresh solely to expand output.'
        return out
    if name in ('propose_plan','get_proposal'): return proposal_summary(result)
    if name=='list_proposals':
        if isinstance(result,list): return [proposal_summary(p) for p in result]
        return {**result,'items':[proposal_summary(p) for p in result['items']]}
    return result
