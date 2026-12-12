"""Agent callable JSON tools. Deliberately no external write tool."""
from .store import Store, valid_date, number, validate
from .analysis import analyze, recommend
from .icu import ICUClient, ICUError, recoverable_activity_id
from . import sleep_rhythm, difficulty, insights, coaching, icu_calendar, coach_guidance, course_history, ride_history, daily, feedback, calendar_plan
from .recovery import assess as assess_recovery
from .protocols import validate_goal, training_objective
from .training import daily_history, recent_history, exclusion
from .ftp import IndoorFTPResolver, error_details
from .evidence import evidence_context, AGENT_WORKFLOW_PROMPT, PROTOCOL_VERSION
from .review import review_data
from .projection import project, safe_proposal
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os

TOOLS = {
 'daily_coach':'Daily decision, authorized ICU and configured Mi refresh, actual rides, adherence, next session and seven-day preview around fixed ICU appointments. {as_of,refresh?,ftp?,include_mi?,device?,timezone?,detail?:human|summary|full}',
 'record_feedback':'One local athlete report. {as_of,text?,ride_date?,activity_id?,event_id?,session_id?,outcome?,feedback?}. Resolve multiple matches before recording.',
 'record_course_feedback':'Record athlete feedback for an existing ICU course without a local coaching block; {event_id,as_of,outcome:completed|substituted|skipped,activity_id?,feedback?:{rpe,work_completed,difficulty,limiter,recovery,recovery_date,notes,workout_start_s}}. Local feedback only; never fabricate reports or modify ICU courses.',
 'prepare_analysis':'Data-first review with optional authorized ICU refresh, including current indoor FTP unless explicitly supplied. {as_of, ftp?, target_id?, history_days?:28, refresh?:true, detail?:full|summary}',
 'import_activities':'Store normalized activity records locally; {records: [...]}',
 'import_training_days':'Confirm complete indoor-cycling logs or rest days; {records:[{date,status:complete|rest|unknown}]}. Local only; no health metrics fabricated.',
 'import_wellness':'Store daily manual wellness records locally; {records: [...]}',
 'import_baseline':'Store manual 1–7 day baseline; {record: {...}}',
 'sync_icu':'Read authorized Intervals.icu activities/wellness into local DB; {oldest, newest}',
 'analyze':'Evidence and missing-data report; {as_of: YYYY-MM-DD, ftp?: watts, detail?:full|summary}',
 'propose_plan':'Save a local draft with ICU appointments fixed and additional sessions only on free dates; {as_of, ftp?: watts, protocol?:auto|conservative|short_intervals|sweet_spot|threshold, detail?:full|summary}',
 'analyze_trends':'Joint analysis over two series: zone distribution, monotony/strain, lagged correlations, efficiency trend, decoupling; {as_of, weeks?:4, ftp?}. Read-only, no network.',
 'sync_streams':'Fetch per-sample ICU streams (time/watts/heartrate) for recent activities so intra-ride analysis is possible; {oldest, newest, max_activities?:8}. Read-only.',
 'set_goal':'Store individual targets and time constraints for power-first coaching; {goal:{type?,target_ftp_w?,target_date?,sleep_target_hours?:6..12,weekly_hours?,weekly_sessions?,availability?,max_session_minutes?,max_weekly_increase_pct?,preferred_protocol?,target_wkg?,note?}}. Local only.',
 'get_goal':'Read the stored athlete goal; {}. Local only.',
 'get_icu_workouts':'Read existing ICU planned workouts; {oldest,newest,refresh?:true,detail?:full|summary|human}. GET only; preserves structured steps, never changes courses or counts plans as actual training.',
 'preview_icu':'Export minimal fixed-watt preview only; {proposal_id, account, timezone, ftp?: legacy or exact match, selection?:next|week}',
 'list_proposals':'Read local drafts. {} preserves legacy list; {limit?:20, after?:0, detail?:full|summary} enables bounded pagination.',
 'prune_proposals':'Delete local drafts that are expired or superseded; {confirm?: bool}. Dry run by default; local DB only, never a remote calendar.',
 'get_proposal':'Read one local draft by ID, filtered for provenance; {proposal_id, detail?:full|summary}',
 'sync_mifitness':'Import Mi Fitness with separate source snapshots and diagnostics; {days?:7, device?, as_of?, cloud?:true, timezone?:Asia/Shanghai}',
 'start_coaching':'Activate a chosen local proposal as a persistent rolling block; {proposal_id,as_of,weeks?:4}. No external write.',
 'record_checkin':'Record current athlete-reported recovery separately from wearables; {as_of,recovery:recovered|normal_tired|not_recovered,limiter?:none|fatigue|illness|pain,notes?}. Do not fabricate subjective reports.',
 'coach_review':'Review active plan, actual rides, unpaired sessions, feedback, next comparable dose; {as_of,ftp?,detail?:full|summary|human}. Read-only.',
 'record_training':'Confirm a prescribed session or record athlete feedback; {session_id,as_of,outcome?:completed|substituted|skipped|unconfirmed,activity_id?,feedback?:{rpe,work_completed:all|partial|none|unknown,difficulty:easy|about_right|too_hard,limiter:none|time|equipment|fatigue|illness|pain|other,recovery:recovered|normal_tired|not_recovered,recovery_date,notes,workout_start_s}}. Never invent feedback.',
 'update_coaching':'Preview/apply remaining-week or next-week revision; {as_of,ftp?,apply?:false,detail?:full|summary|human}. Preserve past/completed sessions; never write a remote calendar.',
 'end_coaching':'Close a local coaching block and retain its history; {as_of,reason}.',
 'data_health':'Report how fresh each data source is, so "no data" can be told apart from "sync failed"; {}',
}

def _validated_sync_rows(rows,kind):
    """Keep valid siblings; never log raw bad records or validator messages."""
    rejected=getattr(rows,'rejected_rows',[])
    skipped=len(rejected)
    ids={recoverable_activity_id(row.get('id')) for row in rejected} if kind=='activity' else set()
    accepted=[]
    for row in rows:
        try:
            accepted.append(validate(row,kind))
        except (ValueError,TypeError,ArithmeticError,RecursionError):
            skipped+=1
            if kind=='activity' and isinstance(row,dict):
                ids.add(recoverable_activity_id(row.get('id')))
    return accepted,skipped,sorted(i for i in ids if i is not None)

class Service:
    def __init__(self,db_path):
        self.store=Store(db_path)
        self.ftp_resolver=IndoorFTPResolver(self.store)
    def _power_to_weight(self, ftp, goal=None):
        """W/kg from the platform weight; never invent a weight to make a target fit."""
        stored=self.store.records('athlete')
        athlete=stored[0] if stored else None
        weight=athlete.get('weight_kg') if athlete else None
        if weight is None:
            return {'status':'missing_weight',
                    'hint':'Set body weight in Intervals.icu so W/kg can be computed.'}
        if not ftp:
            return {'status':'missing_ftp','weight_kg':weight}
        target=(goal or {}).get('target_wkg')
        out={'status':'ok','weight_kg':weight,'ftp_w':ftp,
             'wkg':round(ftp/weight,2),
             'weight_observed_at':athlete.get('observed_at'),
             'weight_source':'intervals.icu athlete profile (icu_weight)'}
        if isinstance(target,(int,float)) and not isinstance(target,bool):
            watts=round(target*weight,1)
            out['target']={'wkg':target,'ftp_w':watts,
                           'gap_w':round(watts-ftp,1),
                           'gap_pct':round((watts-ftp)/ftp*100,1) if ftp else None}
        return out
    def call(self,name,args):
        if not isinstance(args,dict): raise ValueError('arguments must be an object')
        args=dict(args)
        detail=args.pop('detail','human' if name=='daily_coach' else 'full')
        supported=('daily_coach','analyze','prepare_analysis','propose_plan','list_proposals','get_proposal','coach_review','update_coaching','get_icu_workouts')
        if detail not in ('full','summary','human') or (detail!='full' and name not in supported): raise ValueError('invalid detail')
        return project(name,self._call(name,args),detail)
    def _call(self,name,args,*,launch=None):
        if not isinstance(args,dict): raise ValueError('arguments must be an object')
        if name not in TOOLS: raise ValueError('unknown or disabled tool; external writes are not implemented')
        expected={'daily_coach':{'as_of','refresh','include_mi','ftp','device','timezone'},
                  'record_feedback':{'as_of','text','activity_id','ride_date','event_id','session_id','outcome','feedback'},
                  'record_course_feedback':{'event_id','as_of','outcome','activity_id','feedback'},'prepare_analysis':{'as_of','ftp','target_id','history_days','refresh'},'import_activities':{'records'},'import_training_days':{'records'},'import_wellness':{'records'},'import_baseline':{'record'},'sync_icu':{'oldest','newest'},'analyze':{'as_of','ftp','history_days'},'propose_plan':{'as_of','ftp','protocol'},'analyze_trends':{'as_of','weeks','ftp'},'sync_streams':{'oldest','newest','max_activities'},'set_goal':{'goal'},'get_goal':set(),'get_icu_workouts':{'oldest','newest','refresh'},'list_proposals':{'limit','after'},'get_proposal':{'proposal_id'},'prune_proposals':{'confirm'},'sync_mifitness':{'days','device','as_of','cloud','timezone'},'data_health':set(),'preview_icu':{'proposal_id','account','timezone','ftp','selection'},
                  'start_coaching':{'proposal_id','as_of','weeks'},'coach_review':{'as_of','ftp'},
                  'record_training':{'session_id','as_of','outcome','activity_id','feedback'},
                  'update_coaching':{'as_of','ftp','apply'},'end_coaching':{'as_of','reason'},'record_checkin':{'as_of','recovery','limiter','notes'}}[name]
        if set(args)-expected: raise ValueError('unexpected arguments')
        if name=='get_icu_workouts':
            refresh=args.get('refresh',True)
            if type(refresh) is not bool: raise ValueError('refresh must be boolean')
            reader=icu_calendar.fetch if refresh else icu_calendar.read
            return reader(self.store,args.get('oldest'),args.get('newest'))
        if name=='daily_coach': return daily.run(self,**args)
        if name=='record_feedback': return feedback.record(self.store,**args)
        if name=='record_course_feedback': return course_history.record(self.store,**args)
        if name=='record_checkin': return coaching.checkin(self.store,**args)
        if name=='start_coaching':
            proposal=self.store.get_proposal(args.get('proposal_id'))
            if proposal is None: raise ValueError('proposal not found')
            block=coaching.start(self.store,safe_proposal(proposal),args.get('as_of'),args.get('weeks',4))
            return {'block_id':block['id'],'revision':block['revision'],'status':block['status'],
                    'sessions':block['weeks'][-1]['sessions'],'next_step':'coach_review for the ongoing plan and feedback.',
                    'external_write_enabled':False}
        if name=='record_training':
            block=coaching.record(self.store,**args)
            return {'block_id':block['id'],'revision':block['revision'],'change':block['last_change'],
                    'next_step':'coach_review, then update_coaching to preview the next comparable dose.',
                    'external_write_enabled':False}
        if name=='end_coaching':
            return coaching.end(self.store,**args)
        if name=='preview_icu':
            from .workout_export import preview
            proposal=self.store.get_proposal(args['proposal_id'])
            if proposal is None: raise ValueError('proposal not found')
            basis=proposal['plan'].get('ftp_basis',{})
            if basis.get('account') is not None:
                current=self.store.indoor_ftp(basis['account'])
                if not current or current['status'] != 'available' or current['watts'] != basis['watts']:
                    raise ValueError('FTP basis changed or no longer usable; regenerate')
            if safe_proposal(proposal).get('payload_withheld'): raise ValueError('proposal evidence unavailable; regenerate')
            return preview(proposal,args['account'],args['timezone'],args.get('ftp'),args.get('selection','next'))
        if name=='sync_mifitness':
            from .mifitness import collect, DEFAULT_DEVICE, DEFAULT_TIMEZONE
            from zoneinfo import ZoneInfo
            days=args.get('days',7)
            if type(days) is not int or not 1<=days<=90: raise ValueError('days must be 1..90')
            device=args.get('device',DEFAULT_DEVICE)
            if not isinstance(device,str) or not 1<=len(device)<=80: raise ValueError('invalid device')
            cloud=args.get('cloud',True)
            if type(cloud) is not bool: raise ValueError('cloud must be a boolean')
            zone=args.get('timezone',DEFAULT_TIMEZONE)
            ZoneInfo(zone)
            end=date.fromisoformat(valid_date(args['as_of'])) if args.get('as_of') is not None else None
            batch=collect(days,end,device,cloud=cloud,timezone=zone)
            rows=batch.pop('records')
            extras=batch.pop('extras')
            with self.store.db:
                stored=sum(self.store.save_wellness(records,source,_commit=False)
                           for source,records in rows.items())
                extra_count=self.store.put_many('day_extra',extras,_commit=False)
                # Archive the previous rolling window before a shorter sync replaces it.
                previous = next((s for s in self.store.records("source_sync") if s["id"]=="mifitness"),{})
                self.store.put_many("sleep_episode",sleep_rhythm.episodes(previous)+sleep_rhythm.episodes(batch),_commit=False)
                provenance=[row for row in self.store.wellness_provenance()
                            if batch['oldest']<=row['date']<=batch['newest']]
                overrides=[]
                for row in provenance:
                    fields=[field for field,source in row['selected_sources'].items()
                            if source=='manual' and any(values.get(field) is not None
                               for name,values in row['sources'].items() if name!='manual')]
                    if fields:
                        overrides.append({'date':row['date'],'fields':sorted(fields),
                                          'device_label_matches':row['sources']['manual'].get('device')==device})
                batch['manual_overrides']=overrides
                batch['cached_source_days']={name:sum('mifitness_'+name in row['sources'] for row in provenance)
                    for name,state in batch['sources'].items() if state['status'] in ('failed','disabled','empty')}
                diagnostic={**batch,'id':'mifitness','attempted_at':datetime.now(timezone.utc).isoformat()}
                self.store.put_many('source_sync',[diagnostic],_commit=False)
            updated_dates={row['date'] for records in rows.values() for row in records}
            return {**batch,'stored':len(updated_dates),'source_records_stored':stored,
                    'days_requested':days,'day_extras_stored':extra_count,
                    'records_with_hrv':sum(row.get('hrv_ms') is not None for records in rows.values() for row in records),
                    'override_note':'Existing manual values take priority and are preserved; review conflicts before changing them.',
                    'external_write_enabled':False}
        if name=='data_health':
            from .mifitness import freshness, field_freshness, one_sided_gap
            mi=freshness()
            wellness=[r for r in self.store.records('wellness') if r.get('sleep_hours') is not None]
            newest=max((r.get('date') for r in wellness if isinstance(r.get('date'),str)),default=None)
            history=self.store.sync_history()
            last=history[0] if history else None
            problems=[]
            # The Mi Fitness source store and this plugin's merged wellness age
            # independently. A stale source only matters when it actually left the
            # merged data stale, otherwise the check raises a false alarm for data
            # that a newer sync already delivered.
            plugin_age=(date.today()-date.fromisoformat(newest)).days if newest else None
            mi_attempt=next((row for row in self.store.records('source_sync') if row['id']=='mifitness'),None)
            if mi.get('status')=='failed':
                problems.append('Mi Fitness local read failed: '+mi['reason'])
            if mi_attempt and mi_attempt['status'] in ('failed','partial'):
                problems.append('the latest Mi Fitness import was '+mi_attempt['status'])
            if mi.get('age_days') is None:
                problems.append('no Mi Fitness sleep data found')
            elif mi['age_days']>2 and (plugin_age is None or plugin_age>2):
                problems.append(f"Mi Fitness sleep is {mi['age_days']} days old; check the upstream sync status")
            if newest is None:
                problems.append('no usable wellness stored in this plugin')
            if last and last.get('status')!='success':
                problems.append('the latest Intervals.icu sync did not succeed')
            coverage=field_freshness(self.store.records('wellness'))
            gaps=one_sided_gap(coverage)
            warnings=[]
            if gaps:
                detail=', '.join(f"{field} ({coverage[field]['age_days']}d)" if coverage[field]['age_days'] is not None else f"{field} (unavailable)" for field in gaps)
                warnings.append(f"One-sided source gap: {detail} have no recent readings while other fields are current. Treat it as a missing feed, not as missing training.")
            return {'ok':not problems,'problems':problems,'warnings':warnings,'mi_fitness':mi,
                    'plugin_wellness_day':newest,'plugin_wellness_age_days':plugin_age,
                    'field_freshness':coverage,'one_sided_fields':gaps,
                    'latest_icu_attempt':last,'latest_mifitness_attempt':mi_attempt,
                    'wellness_source_freshness':{
                        source:field_freshness([row['sources'][source] for row in self.store.wellness_provenance() if source in row['sources']])
                        for source in ('manual','mifitness_local','mifitness_cloud','icu')},
                    'external_write_enabled':False}
        if name in ('import_activities','import_wellness'):
            rows=args.get('records')
            if not isinstance(rows,list) or len(rows)>10000: raise ValueError('records must be a list with at most 10000 entries')
            return {'stored':self.store.put_many('activity',rows) if name=='import_activities' else self.store.save_wellness(rows,'manual')}
        if name=='import_training_days':
            rows=args.get('records')
            if not isinstance(rows,list) or len(rows)>10000:
                raise ValueError('records must be a list with at most 10000 entries')
            return {'stored':self.store.put_many('training_day',rows),'scope':'indoor_cycling'}
        if name=='import_baseline': return {'stored':self.store.put_many('baseline',[args['record']])}
        if name=='prune_proposals':
            confirm=args.get('confirm',False)
            if not isinstance(confirm,bool): raise ValueError('confirm must be a boolean')
            return self.store.prune_proposals(confirm=confirm)
        if name=='sync_icu':
            valid_date(args.get('oldest')); valid_date(args.get('newest'))
            span=(date.fromisoformat(args['newest'])-date.fromisoformat(args['oldest'])).days
            if not 0 <= span <= 366: raise ValueError('invalid date range')
            try:
                client=ICUClient.from_env()
                activities=client.activities(args['oldest'],args['newest'])
                wellness=client.wellness(args['oldest'],args['newest'])
                activities,n,skipped_ids=_validated_sync_rows(activities,'activity')
                wellness,m,_=_validated_sync_rows(wellness,'wellness')
                hr_flags=[r.get('heart_rate_quality') for r in activities if r.get('source_status')=='independent']
                diagnostics={'activities_skipped':n,'wellness_skipped':m,'skipped_activity_ids':skipped_ids,
                             'heart_rate_missing_zero':hr_flags.count('missing_zero'),'heart_rate_invalid':hr_flags.count('invalid')}
                status='partial' if n or m else 'success'
                activity_count,wellness_count=self.store.save_icu_sync(args['oldest'],args['newest'],activities,wellness,status,diagnostics)
            except Exception:
                self.store.log_sync(args['oldest'],args['newest'],'failed')
                raise
            conflicts=[r for r in self.store.wellness_provenance() if args['oldest'] <= r['date'] <= args['newest'] and r['conflict_fields']]
            return {'status':status,'activities_stored':activity_count,'wellness_stored':wellness_count,
                    **{k:v for k,v in diagnostics.items() if k!='skipped_activity_ids'},
                    'conflicts':conflicts,'merge_policy':'manual_non_null_priority; HRV group kept together','external_write_enabled':False}
        if name=='get_proposal':
            proposal=self.store.get_proposal(args.get('proposal_id'))
            if proposal is None: raise ValueError('proposal not found')
            return safe_proposal(proposal)
        if name=='list_proposals':
            if args:
                page=self.store.proposal_page(args.get('limit',20),args.get('after',0))
                return {**page,'items':[safe_proposal(p) for p in page['items']]}
            return [safe_proposal(p) for p in self.store.proposals()]
        if name=='set_goal':
            goal=validate_goal(args.get('goal'))
            record={**goal,'id':'current','set_on':date.today().isoformat()}
            self.store.put_many('goal',[record])
            return {'goal':record,'stored':1}
        if name=='get_goal':
            goals=self.store.records('goal')
            return {'goal':goals[0] if goals else None}
        if name=='sync_streams':
            valid_date(args.get('oldest')); valid_date(args.get('newest'))
            span=(date.fromisoformat(args['newest'])-date.fromisoformat(args['oldest'])).days
            if not 0<=span<=366: raise ValueError('invalid date range')
            limit=args.get('max_activities',8)
            if type(limit) is not int or not 1<=limit<=50: raise ValueError('max_activities must be 1..50')
            client=ICUClient.from_env()
            existing={row['id'] for row in self.store.records('activity_stream') if row.get('sampling')=='native'}
            _,quarantined=self.store.icu_sync_scope(args['oldest'],args['newest'])
            candidates=[activity for activity in self.store.records('activity')
                        if args['oldest']<=str(activity.get('date') or '')<=args['newest']
                        and activity.get('id') not in existing
                        and exclusion(activity,quarantined) is None
                        and any(isinstance(activity.get(k),(int,float)) for k in ('normalized_power_w','avg_power_w'))]
            candidates.sort(key=lambda activity:str(activity.get('date') or ''),reverse=True)
            stored,failed=[],[]
            for activity in candidates[:limit]:
                try:
                    payload=client.streams(activity['id'])
                except (ICUError,ValueError) as exc:
                    failed.append({'id':activity['id'],'reason':getattr(exc,'reason','invalid_stream')})
                    continue
                payload['date']=activity.get('date')
                self.store.put_many('activity_stream',[payload])
                stored.append({'id':activity['id'],'date':activity.get('date'),
                               'points':payload['points'],'step_s':payload['step_s']})
            return {'stored':stored,'failed':failed,
                    'candidates_remaining':max(0,len(candidates)-len(stored)-len(failed))}
        if name=='analyze_trends':
            valid_date(args.get('as_of'))
            weeks=args.get('weeks',4)
            if type(weeks) is not int or not 1<=weeks<=26: raise ValueError('weeks must be 1..26')
            ftp_arg=args.get('ftp')
            if ftp_arg is not None: number(ftp_arg,30,700,'ftp')
            ftp_basis=self.ftp_resolver.basis(manual=ftp_arg,as_of=args['as_of'],
                                              requested=os.environ.get('INTERVALS_ATHLETE_ID','0'),
                                              key=os.environ.get('INTERVALS_API_KEY'),refreshed=False)
            streams={row['id']:row for row in self.store.records('activity_stream')}
            start=(date.fromisoformat(args['as_of'])-timedelta(days=weeks*7-1)).isoformat()
            sync_days,quarantined=self.store.icu_sync_scope(start,args['as_of'])
            result=insights.build(self.store.records('activity'),self.store.records('wellness'),
                                  streams,args['as_of'],ftp_basis['watts'],weeks=weeks,
                                  provenance=self.store.wellness_provenance(),
                                  training_days=self.store.records('training_day'),
                                  sync_days=sync_days,quarantined=quarantined)
            result['ftp_basis']=ftp_basis
            result['day_extra_available']=len(self.store.records('day_extra'))
            result['course_execution']=course_history.build(self.store,args['as_of'],ftp_basis['watts'],days=weeks*7)
            result['training_response']=coaching.training_response(self.store,{
                'ftp_w':ftp_basis['watts'],'course_execution':result['course_execution'],
                'subjective_recovery':coaching.subjective_context(self.store,args['as_of'])},args['as_of'])
            result['ride_history']=ride_history.build(self.store,args['as_of'],result['course_execution'],days=weeks*7)
            goal=next(iter(self.store.records("goal")),{})
            result["sleep_rhythm"]=sleep_rhythm.build(self.store,args["as_of"],goal.get("sleep_target_hours"))
            result["difficulty_review"]=difficulty.build(self.store,result,args["as_of"])
            result["findings"].extend(ride_history.describe(result["ride_history"]))
            result["findings"].extend(sleep_rhythm.describe(result["sleep_rhythm"]))
            result["findings"].extend(difficulty.describe(result["difficulty_review"]))
            result['findings'].extend(course_history.evidence_text(result['course_execution']))
            result['protocol_version']=PROTOCOL_VERSION
            return result
        valid_date(args.get('as_of'))
        ftp=args.get('ftp')
        if ftp is not None: number(ftp,30,700,'ftp')
        requested_history='history_days' in args
        history_days=args.get('history_days',28)
        if type(history_days) is not int or not 3 <= history_days <= 90: raise ValueError('history_days must be 3..90')
        reference_days=history_days if name=='analyze' and requested_history else 7
        target_id=args.get('target_id')
        if target_id is not None and (not isinstance(target_id,str) or not 1 <= len(target_id) <= 200): raise ValueError('invalid target_id')
        requested=os.environ.get('INTERVALS_ATHLETE_ID','0')
        key=os.environ.get('INTERVALS_API_KEY')
        settings_refreshed=False
        sync_error=None
        if name=='prepare_analysis':
            refresh=args.get('refresh',True)
            if not isinstance(refresh,bool): raise ValueError('refresh must be boolean')
            if refresh:
                oldest=(date.fromisoformat(args['as_of'])-timedelta(days=history_days-1)).isoformat()
                if not key:
                    self.store.log_sync(oldest,args['as_of'],'not_configured')
                else:
                    calendar_start=(date.fromisoformat(args['as_of'])-timedelta(days=89)).isoformat() if launch is not None else oldest
                    icu_calendar.fetch(self.store,calendar_start,
                        (date.fromisoformat(args['as_of'])+timedelta(days=7)).isoformat())
                    try:
                        synced=self.call('sync_icu',{'oldest':oldest,'newest':args['as_of']})
                        if launch is not None: launch['icu']=synced.get('status','success')
                    except Exception as exc:
                        sync_error=error_details(exc,'sync')
                        if launch is not None: launch['icu']='failed'
                    if not sync_error:
                        try: self.store.remember_load_model(ICUClient.from_env().load_model(oldest,args['as_of']))
                        except Exception: pass
                    if ftp is None:
                        settings_refreshed=self.ftp_resolver.refresh(ICUClient.from_env,requested,key)
                    # Body weight lives on the platform profile and is the only way to
                    # express a target in W/kg; keep it with the rest of the cache.
                    try:
                        profile=ICUClient.from_env().athlete_profile()
                        if profile.get('weight_kg') is not None:
                            self.store.put_many('athlete',[{'id':'current',
                                'weight_kg':profile['weight_kg'],
                                'height_cm':profile.get('height_cm'),
                                'observed_at':datetime.now(timezone.utc).isoformat()}])
                    except Exception: pass
        ftp_basis=self.ftp_resolver.basis(manual=ftp,as_of=args['as_of'],requested=requested,key=key,refreshed=settings_refreshed)
        ftp=ftp_basis['watts']
        course_stream_sync={'stored':[],'failed':[]}
        if name=='prepare_analysis' and args.get('refresh',True) and key:
            pending=course_history.build(self.store,args['as_of'],ftp,days=90 if launch is not None else 28)
            available=course_history.eligible(self.store,args['as_of'])
            for ident in pending['pending_stream_ids']:
                try:
                    payload=ICUClient.from_env().streams(ident)
                except (ICUError,ValueError) as exc:
                    course_stream_sync['failed'].append({'id':ident,'reason':getattr(exc,'reason','invalid_stream')})
                    continue
                payload['date']=available[ident]['date']
                self.store.put_many('activity_stream',[payload])
                course_stream_sync['stored'].append(ident)
            if launch is not None:
                try:
                    launch['streams']=self.call('sync_streams',{'oldest':oldest,'newest':args['as_of'],'max_activities':12})
                except Exception:
                    launch['streams']={'status':'failed','stored':[],'failed':[]}
                launch['course_streams']=course_stream_sync
        activities=self.store.records('activity')
        wellness=self.store.records('wellness')
        # Analysing "today" before today's health data exists would otherwise return
        # seven empty dimensions. An ICU row can exist with only CTL/ATL filled, so
        # check for usable health fields, not just for the row, then fall back to the
        # newest day that actually has them.
        def _has_health(row):
            return any(row.get(k) is not None for k in ('sleep_hours','hrv_ms','resting_hr_bpm',
                                                         'bedtime','deep_sleep_pct','light_sleep_pct'))
        analysis_date=args['as_of']
        today_row=next((r for r in wellness if r.get('date')==args['as_of']),None)
        if today_row is None or not _has_health(today_row):
            earlier=[r['date'] for r in wellness if isinstance(r.get('date'),str)
                     and r['date']<args['as_of'] and _has_health(r)]
            if earlier: analysis_date=max(earlier)
        baselines=[b for b in self.store.records('baseline') if b['period_end']<args['as_of']]
        baseline=baselines[-1] if baselines else None
        start=(date.fromisoformat(args['as_of'])-timedelta(days=history_days-1)).isoformat()
        load_start=(date.fromisoformat(args['as_of'])-timedelta(days=6)).isoformat()
        sync_attempts=self.store.sync_history()
        day_coverage,quarantined=self.store.icu_sync_scope(start,args['as_of'])
        evidence=evidence_context(activities,args['as_of'],target_id,history_days,sync_attempts,
                                  day_coverage=day_coverage,quarantined_ids=quarantined)
        access=evidence['data_access']
        rejected=set(access.pop('rejected_target_ids',[])) | quarantined
        entries=[r for r in activities if r['id'] not in rejected]
        result=analyze(entries,wellness,baseline,analysis_date,ftp,window_days=reference_days,
                       load_as_of=args['as_of'],provenance=self.store.wellness_provenance())
        planning_start=(date.fromisoformat(args['as_of'])-timedelta(days=27)).isoformat()
        planning_sync,planning_rejected=self.store.icu_sync_scope(planning_start,args['as_of'])
        result['training_history']=recent_history(daily_history(
            activities,args['as_of'],ftp,training_days=self.store.records('training_day'),
            sync_days=planning_sync,quarantined=planning_rejected))
        if analysis_date!=args['as_of']:
            result['requested_as_of']=args['as_of']
            result['data_date']=analysis_date
            result['data_age_days']=(date.fromisoformat(args['as_of'])-date.fromisoformat(analysis_date)).days
        quarantined_load=any(r['id'] in rejected and load_start <= r['date'] <= args['as_of'] for r in activities)
        if access.get('load_window_partial') or quarantined_load:
            result['load']['tss_complete']=False
            result['load']['incomplete_due_to_partial_sync']=True
            result['warnings'].append('Partial ICU sync or quarantined cached activities make this load incomplete; known-only estimates are not total load.')
        result['ftp_basis']=ftp_basis
        result['subjective_history']=coaching.subjective_history(self.store,args['as_of'])
        result['subjective_recovery']=next((r for r in result['subjective_history'] if r['date']==args['as_of']),None)
        result['load_model']=self.store.load_model_on(args['as_of'])
        stored_goals=self.store.records('goal')
        current_goal=stored_goals[0] if stored_goals else None
        result['power_to_weight']=self._power_to_weight(ftp,current_goal)
        result['training_objective']=training_objective(current_goal,ftp,result['power_to_weight'])
        result['icu_calendar']=icu_calendar.context(self.store,args['as_of'])
        provenance=[r for r in self.store.wellness_provenance() if result['reference_window']['start'] <= r['date'] <= args['as_of']]
        result['wellness_provenance']=provenance
        if sync_error:
            access['refresh_error']=sync_error
        result['data_review']=review_data(result,evidence,[r for r in provenance if r['conflict_fields']])
        snapshot={'as_of':args['as_of'],'ftp':{k:v for k,v in ftp_basis.items() if k not in ('source','refresh_error')},'activities':entries,'wellness':wellness,'baseline':baseline,'provenance':provenance,'sync':sync_attempts,'sync_days':day_coverage,'quarantined':sorted(rejected),'target_id':target_id,'history_days':history_days,'training_days':self.store.records('training_day'),'planning_sync':planning_sync,'planning_rejected':sorted(planning_rejected),'goal':current_goal}
        result["sleep_rhythm"] = sleep_rhythm.build(self.store,args["as_of"],(current_goal or {}).get("sleep_target_hours"))
        snapshot["sleep_rhythm"] = result["sleep_rhythm"]
        result['recovery_assessment']=assess_recovery(result,date.fromisoformat(args['as_of']))
        result['course_execution']=course_history.build(self.store,args['as_of'],ftp)
        result['ride_history']=ride_history.build(self.store,args['as_of'],result['course_execution'])
        result["difficulty_review"] = difficulty.build(self.store,result,args["as_of"])
        snapshot["ride_history"]=result["ride_history"]
        snapshot["difficulty_review"]=result["difficulty_review"]
        result['course_stream_sync']=course_stream_sync
        snapshot['course_execution']=result['course_execution']
        result['training_response']=coaching.training_response(self.store,result,args['as_of'])
        snapshot['training_response']=result['training_response']
        result['coach_guidance']=coach_guidance.build(result,current_goal)
        snapshot['training_objective']=result['training_objective']
        snapshot['icu_calendar']=result['icu_calendar']
        snapshot['subjective_history']=result['subjective_history']
        snapshot['recovery_trends']=result['recovery_trends']
        result['data_review']['snapshot_id']=hashlib.sha256(json.dumps(snapshot,sort_keys=True,allow_nan=False).encode()).hexdigest()
        result['agent_workflow']=AGENT_WORKFLOW_PROMPT
        result['protocol_version']=PROTOCOL_VERSION
        if name in ('analyze','prepare_analysis'): return result
        if name=='coach_review':
            review=coaching.review(self.store,result,args['as_of'])
            if result['icu_calendar']['workouts']:
                calendar_plan.attach(self.store,result,args['as_of'],review,current_goal)
            daily.support(review,result,args["as_of"])
            return {**review, 'as_of':args['as_of'],
                    **{k:result[k] for k in ('ride_history','recovery_assessment','reference_window','ftp_w','training_response')}}
        if name=='update_coaching':
            return coaching.update(self.store,result,args['as_of'],current_goal,args.get('apply',False))
        if calendar_plan.incomplete(result['icu_calendar']) or (
                result['icu_calendar']['workouts'] and result['data_review']['recommendation_permission']=='needs_data'):
            return icu_calendar.existing_plan_result(result)
        active=self.store.active_coach()
        if active:
            return {'status':'active_coaching','plan':None,'saved':False,'block_id':active['id'],
                    'next_step':'Use coach_review and update_coaching for the existing plan; end_coaching before starting another block.',
                    'external_write_enabled':False}
        if result['data_review']['recommendation_permission']=='needs_data':
            return {'status':'needs_data','plan':None,'saved':False,'external_write_enabled':False,'data_review':result['data_review'],'ftp_basis':ftp_basis,
                    'next_step':'Check existing authorized activity records with prepare_analysis first; ask only for evidence still unavailable afterwards.'}
        plan=recommend(result,ftp,args['as_of'],
                       goal=current_goal,
                       protocol=args.get('protocol'))
        plan['icu_calendar']=result['icu_calendar']
        plan['data_review']=result['data_review']
        plan['ftp_basis']=ftp_basis
        return self.store.proposal(plan)
