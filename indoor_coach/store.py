"""Local, parameterized SQLite persistence. No credentials or raw API payloads."""
import json
import math
import sqlite3
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path
from .provenance import enforce_provenance

ACTIVITY_FIELDS = {'id','date','sport','indoor','duration_s','avg_power_w','normalized_power_w','avg_hr_bpm','source','restricted','available_fields','withheld_reason','source_status','hr_zone_upper_bpm','hr_zone_time_s','heart_rate_quality','value_provenance','notes','cadence_rpm','start_local','route_id','carbs_ingested','icu_rpe'}
WELLNESS_FIELDS = {'date','sleep_hours','bedtime','hrv_ms','hrv_type','device','resting_hr_bpm','deep_sleep_pct','light_sleep_pct'}
BASELINE_FIELDS = WELLNESS_FIELDS - {'date'} | {'sample_count','period_start','period_end','source'}

# Kinds that are stored as opaque, bounded JSON payloads keyed by one field. They
# need no schema of their own, but they still get JSON/NaN/size validation.
GENERIC_KINDS = {
    'ride_feedback': 'id',
    'course_feedback': 'id',    # dated athlete feedback on an ICU course; raw data unchanged
    'icu_calendar': 'id',     # account-scoped read-only planned-workout snapshot
    'coach_checkin': 'date',   # athlete-reported recovery, separate from wearable data
    'training_day': 'date',    # explicit complete / rest / unknown indoor-cycling day
    'day_extra': 'date',        # steps, spo2, stress per day
    'activity_stream': 'id',    # downsampled time/watts/heartrate per activity
    'goal': 'id',               # athlete goal used by the planner
    'sleep_episode': 'id',
    'source_sync': 'id',       # latest sanitized ingestion result per connector
    'athlete': 'id',            # body weight/height read from the platform
}

def _validate_generic(data, key_field, kind=None):
    if not isinstance(data, dict):
        raise ValueError('record must be an object')
    key = data.get(key_field)
    if not isinstance(key, str) or not 1 <= len(key) <= 100:
        raise ValueError(f'{key_field} required')
    if kind == 'training_day':
        if set(data)-{'date','status'}:
            raise ValueError('unsupported training_day fields')
        valid_date(data.get('date'))
        if data.get('status') not in ('complete','rest','unknown'):
            raise ValueError('training_day status must be complete, rest or unknown')
    if kind == 'athlete':
        if data.get('weight_kg') is not None:
            number(data['weight_kg'], 20, 300, 'weight_kg')
        if data.get('height_cm') is not None:
            number(data['height_cm'], 80, 260, 'height_cm')
    try:
        encoded = json.dumps(data, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError('record is not JSON serialisable or holds NaN') from None
    if len(encoded) > 2_000_000:
        raise ValueError('record too large')
    return data

def valid_date(value):
    if not isinstance(value,str) or date.fromisoformat(value).isoformat()!=value:
        raise ValueError('date must be YYYY-MM-DD')
    return value

def number(value, low, high, name):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} outside supported range [{low}, {high}]')

def validate(data, kind):
    if not isinstance(data,dict): raise ValueError('record must be an object')
    if kind in GENERIC_KINDS: return _validate_generic(data, GENERIC_KINDS[kind], kind)
    allowed = {'activity':ACTIVITY_FIELDS,'wellness':WELLNESS_FIELDS,'baseline':BASELINE_FIELDS}[kind]
    if set(data)-allowed: raise ValueError('unsupported fields: '+', '.join(sorted(set(data)-allowed)))
    d = dict(data)
    if kind != 'baseline': valid_date(d.get('date'))
    if kind=='activity':
        if not isinstance(d.get('id'),str) or not 1<=len(d['id'])<=200: raise ValueError('activity id required')
        if d.get('indoor') not in (True,False,None) or (d.get('indoor') is not None and not isinstance(d['indoor'],bool)): raise ValueError('indoor must be boolean or null')
        if d.get('restricted') not in (True,False,None) or (d.get('restricted') is not None and not isinstance(d['restricted'],bool)): raise ValueError('restricted must be boolean or null')
        quality=d.get('heart_rate_quality')
        if quality not in (None,'missing_zero','invalid') or (quality is not None and d.get('avg_hr_bpm') is not None): raise ValueError('invalid average heart-rate quality')
    if d.get('source_status') not in (None,'independent','restricted','unknown'): raise ValueError('invalid source_status')
    # Declared provenance of the VALUES, independent of who supplied the row:
    # 'measured' is device-recorded, 'self_reported' is recalled by the athlete,
    # 'estimated' is derived from a template or another model. Never infer it
    # silently from the source name alone in output.
    if d.get('value_provenance') not in (None,'measured','self_reported','estimated'): raise ValueError('invalid value_provenance')
    if d.get('notes') is not None and (not isinstance(d['notes'],str) or len(d['notes'])>500): raise ValueError('invalid notes')
    for key in ("start_local","route_id"):
        if key in d and (not isinstance(d[key],str) or not 1 <= len(d[key]) <= 100):
            raise ValueError("invalid activity metadata")
    if d.get('available_fields') is not None and (not isinstance(d['available_fields'],list) or any(x not in ACTIVITY_FIELDS for x in d['available_fields'])): raise ValueError('invalid available_fields')
    if d.get('withheld_reason') is not None and (not isinstance(d['withheld_reason'],str) or len(d['withheld_reason'])>1000): raise ValueError('invalid withheld_reason')
    for field in ('hr_zone_upper_bpm','hr_zone_time_s'):
        values=d.get(field)
        if values is not None:
            if not isinstance(values,list) or not 1 <= len(values) <= 12: raise ValueError('invalid zone list')
            for value in values: number(value,1 if field=='hr_zone_upper_bpm' else 0,250 if field=='hr_zone_upper_bpm' else 86400,field)
            if field=='hr_zone_upper_bpm' and any(a>=b for a,b in zip(values,values[1:])): raise ValueError('HR zone boundaries must increase')
    if d.get('hr_zone_time_s') is not None and d.get('hr_zone_upper_bpm') is not None and len(d['hr_zone_time_s'])!=len(d['hr_zone_upper_bpm']): raise ValueError('zone lengths differ')
    ranges = {'carbs_ingested':(0,2000),'icu_rpe':(0,10),'duration_s':(1,86400),'avg_power_w':(0,2500),'normalized_power_w':(0,2500),'avg_hr_bpm':(25,250),'cadence_rpm':(0,250),'sleep_hours':(0,24),'hrv_ms':(0,1000),'resting_hr_bpm':(25,250),'deep_sleep_pct':(0,100),'light_sleep_pct':(0,100),'sample_count':(1,7)}
    for key,(lo,hi) in ranges.items():
        if d.get(key) is not None: number(d[key],lo,hi,key)
    if d.get('bedtime') is not None:
        value=d['bedtime']
        if not isinstance(value,str) or datetime.strptime(value,'%H:%M').strftime('%H:%M')!=value: raise ValueError('bedtime must be HH:MM')
    if d.get('deep_sleep_pct') is not None and d.get('light_sleep_pct') is not None and d['deep_sleep_pct']+d['light_sleep_pct']>100: raise ValueError('sleep stage percentages exceed 100')
    for key in ('sport','source','hrv_type','device'):
        if d.get(key) is not None and (not isinstance(d[key],str) or len(d[key])>200): raise ValueError(f'invalid {key}')
    if kind=='baseline':
        valid_date(d.get('period_start')); valid_date(d.get('period_end'))
        span=(date.fromisoformat(d['period_end'])-date.fromisoformat(d['period_start'])).days+1
        if not 1<=span<=7: raise ValueError('baseline must cover 1 to 7 days')
        if d.get('sample_count') is None or int(d['sample_count'])!=d['sample_count'] or d['sample_count']>span: raise ValueError('valid baseline sample_count required')
    return enforce_provenance(d) if kind == 'activity' else d

def _plan_last_day(plan):
    """Latest calendar day a draft claims, so an untouched draft can be aged out."""
    days = []
    if isinstance(plan, dict):
        for row in plan.get('week_overview') or []:
            if isinstance(row, dict) and isinstance(row.get('date'), str):
                days.append(row['date'])
        nxt = (plan.get('next_workout') or {}).get('date')
        if isinstance(nxt, str):
            days.append(nxt)
    return max(days) if days else None

def proposal_expired(plan, today=None):
    """True when the draft's last scheduled day is already in the past; None if unknown."""
    last = _plan_last_day(plan)
    if last is None:
        return None
    try:
        return date.fromisoformat(last) < (today or date.today())
    except ValueError:
        return None

def decorate_proposals(items):
    """Add read-only expiry/supersede flags without mutating stored drafts.

    Supersede is resolved against the supplied batch only: the highest-rowid draft
    for a given next_workout date wins, so re-proposing the same day retires the
    older copies instead of leaving indistinguishable duplicates.
    """
    latest = {}
    for item in items:
        plan = item.get('plan') if isinstance(item.get('plan'), dict) else {}
        day = (plan.get('next_workout') or {}).get('date')
        if isinstance(day, str):
            latest[day] = item.get('id')
    for item in items:
        plan = item.get('plan') if isinstance(item.get('plan'), dict) else {}
        item['expired'] = proposal_expired(plan)
        day = (plan.get('next_workout') or {}).get('date')
        owner = latest.get(day) if isinstance(day, str) else None
        item['superseded_by'] = owner if owner and owner != item.get('id') else None
    return items

WELLNESS_PRIORITY = ('manual', 'mifitness_cloud', 'mifitness_local', 'icu')
SLEEP_FIELDS = {'sleep_hours', 'bedtime', 'deep_sleep_pct', 'light_sleep_pct'}


def merge_wellness(sources, day):
    """Manual patches win; automatic sleep fields stay with one sleep session."""
    selected = {}
    merged = {'date': day}
    sleep_origin = next((source for source in WELLNESS_PRIORITY[1:]
                         if sources.get(source, {}).get('sleep_hours') is not None), None)
    hrv_origin = next((source for source in WELLNESS_PRIORITY
                       if sources.get(source, {}).get('hrv_ms') is not None), None)
    for field in WELLNESS_FIELDS - {'date'}:
        if field in ('hrv_ms', 'hrv_type', 'device'):
            origin = hrv_origin
        elif sources.get('manual', {}).get(field) is not None:
            origin = 'manual'
        elif field in SLEEP_FIELDS and sleep_origin in ('mifitness_local', 'mifitness_cloud'):
            origin = sleep_origin
        else:
            origin = next((source for source in WELLNESS_PRIORITY
                           if sources.get(source, {}).get(field) is not None), None)
        merged[field] = sources.get(origin, {}).get(field)
        if origin is not None and (merged[field] is not None or field in ('hrv_ms', 'hrv_type', 'device')):
            selected[field] = origin
    return merged, selected


class Store:
    def __init__(self,path):
        self.path=str(path)
        if self.path!=':memory:':
            p=Path(path); p.parent.mkdir(parents=True,exist_ok=True)
            if not p.exists(): p.touch(mode=0o600)
        self.db=sqlite3.connect(self.path)
        self.db.executescript('''CREATE TABLE IF NOT EXISTS records(kind TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(kind,key));
        CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, payload TEXT NOT NULL, status TEXT NOT NULL CHECK(status='proposed'));
        CREATE TABLE IF NOT EXISTS wellness_sources(day TEXT NOT NULL, source TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(day,source));
        CREATE TABLE IF NOT EXISTS sync_attempts(id INTEGER PRIMARY KEY, oldest TEXT, newest TEXT, attempted_at TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS sync_diagnostics(attempt_id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS icu_sync_day(day TEXT PRIMARY KEY, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS icu_rejected_activity(id TEXT PRIMARY KEY, oldest TEXT NOT NULL, newest TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS icu_indoor_ftp(account TEXT PRIMARY KEY, watts REAL, observed_at TEXT, observed_day TEXT, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS icu_credential(scope TEXT PRIMARY KEY, account TEXT NOT NULL, verified_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS icu_load_model(day TEXT PRIMARY KEY, ctl REAL, atl REAL, ramp_rate REAL);
        CREATE TABLE IF NOT EXISTS coach_blocks(id TEXT PRIMARY KEY, status TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS one_active_coach ON coach_blocks(status) WHERE status='active';
        CREATE TABLE IF NOT EXISTS coach_revisions(block_id TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(block_id,revision));
        PRAGMA user_version=7;''')
        self._migrate()
    def _migrate(self):
        # Forward-only, additive migrations; existing rows keep their values.
        columns={row[1] for row in self.db.execute('PRAGMA table_info(icu_load_model)')}
        if 'ramp_rate_basis' not in columns:
            with self.db:
                self.db.execute('ALTER TABLE icu_load_model ADD COLUMN ramp_rate_basis TEXT')
        with self.db:
            self.db.execute('PRAGMA user_version=7')
    def remember_indoor_ftp(self, account, watts, observed_at, observed_day, status):
        with self.db:
            self.db.execute('''INSERT INTO icu_indoor_ftp VALUES(?,?,?,?,?)
                ON CONFLICT(account) DO UPDATE SET watts=excluded.watts, observed_at=excluded.observed_at,
                observed_day=excluded.observed_day, status=excluded.status''',
                (account,watts,observed_at,observed_day,status))
    def mark_indoor_ftp_refresh_failed(self, account):
        with self.db:
            self.db.execute('UPDATE icu_indoor_ftp SET status=? WHERE account=?',('refresh_failed',account))
    def indoor_ftp(self, account):
        row=self.db.execute('SELECT watts,observed_at,observed_day,status FROM icu_indoor_ftp WHERE account=?',(account,)).fetchone()
        return dict(zip(('watts','observed_at','observed_day','status'),row)) if row else None
    def remember_icu_credential(self, scope, account, verified_at):
        with self.db:
            self.db.execute('''INSERT INTO icu_credential VALUES(?,?,?)
                ON CONFLICT(scope) DO UPDATE SET account=excluded.account, verified_at=excluded.verified_at''',
                (scope,account,verified_at))
    def icu_credential(self, scope):
        row=self.db.execute('SELECT account FROM icu_credential WHERE scope=?',(scope,)).fetchone()
        return row[0] if row else None
    def remember_load_model(self, rows):
        with self.db:
            for row in rows:
                self.db.execute('''INSERT INTO icu_load_model (day,ctl,atl,ramp_rate,ramp_rate_basis) VALUES(?,?,?,?,?)
                    ON CONFLICT(day) DO UPDATE SET ctl=excluded.ctl, atl=excluded.atl,
                    ramp_rate=excluded.ramp_rate, ramp_rate_basis=excluded.ramp_rate_basis''',
                    (row['date'],row.get('ctl'),row.get('atl'),row.get('ramp_rate'),row.get('ramp_rate_basis')))
        return len(rows)
    def load_model_on(self, day):
        row=self.db.execute('SELECT day,ctl,atl,ramp_rate,ramp_rate_basis FROM icu_load_model WHERE day<=? ORDER BY day DESC LIMIT 1',(day,)).fetchone()
        if not row: return None
        return {'date':row[0],'ctl':row[1],'atl':row[2],'ramp_rate':row[3],'ramp_rate_basis':row[4]}
    def log_sync(self, oldest, newest, status, diagnostics=None, *, _commit=True):
        from datetime import timezone
        with (self.db if _commit else nullcontext()):
            cursor=self.db.execute('INSERT INTO sync_attempts(oldest,newest,attempted_at,status) VALUES(?,?,?,?)',(oldest,newest,datetime.now(timezone.utc).isoformat(),status))
            if diagnostics:
                self.db.execute('INSERT INTO sync_diagnostics VALUES(?,?)',(cursor.lastrowid,json.dumps(diagnostics,allow_nan=False)))
    def sync_history(self):
        rows=self.db.execute('SELECT oldest,newest,attempted_at,status,payload FROM sync_attempts LEFT JOIN sync_diagnostics ON attempt_id=sync_attempts.id ORDER BY sync_attempts.id DESC LIMIT 20')
        return [dict(zip(('oldest','newest','attempted_at','status'),r[:4]),**({'diagnostics':json.loads(r[4])} if r[4] else {})) for r in rows]
    def save_icu_sync(self, oldest, newest, activities, wellness, status, diagnostics):
        # Publish accepted data and its completeness record in one transaction.
        # Network-level failure is handled before calling this method.
        with self.db:
            n=self.put_many('activity',activities,_commit=False)
            m=self.save_wellness(wellness,'icu',_commit=False)
            self.db.executemany('DELETE FROM icu_rejected_activity WHERE id=?',((row['id'],) for row in activities))
            self.db.executemany('''INSERT INTO icu_rejected_activity VALUES(?,?,?)
                ON CONFLICT(id) DO UPDATE SET oldest=excluded.oldest,newest=excluded.newest''',
                ((ident,oldest,newest) for ident in diagnostics['skipped_activity_ids']))
            start,end=date.fromisoformat(oldest),date.fromisoformat(newest)
            self.db.executemany('INSERT INTO icu_sync_day VALUES(?,?) ON CONFLICT(day) DO UPDATE SET status=excluded.status',
                (((start+timedelta(days=i)).isoformat(),status) for i in range((end-start).days+1)))
            self.log_sync(oldest,newest,status,diagnostics,_commit=False)
        return n,m
    def icu_sync_scope(self, oldest, newest):
        by_day=dict(self.db.execute('SELECT day,status FROM icu_sync_day WHERE day BETWEEN ? AND ?',(oldest,newest)))
        rejected={r[0] for r in self.db.execute('SELECT id FROM icu_rejected_activity WHERE oldest<=? AND newest>=?',(newest,oldest))}
        return by_day,rejected
    def put_many(self,kind,records,*,_commit=True):
        checked=[validate(r,kind) for r in records]
        with (self.db if _commit else nullcontext()):
            for r in checked:
                key=(r[GENERIC_KINDS[kind]] if kind in GENERIC_KINDS
                     else r['id'] if kind=='activity' else r['date'] if kind=='wellness' else r['period_end'])
                self.db.execute('INSERT INTO records VALUES(?,?,?) ON CONFLICT(kind,key) DO UPDATE SET payload=excluded.payload',(kind,key,json.dumps(r,allow_nan=False)))
        return len(checked)
    def records(self,kind):
        return [json.loads(r[0]) for r in self.db.execute('SELECT payload FROM records WHERE kind=? ORDER BY key',(kind,))]
    def save_wellness(self, records, source, *, _commit=True):
        """Keep normalized source snapshots; manual non-null values win conflicts.

        HRV value/type/device are selected together, never mixed across sources.
        Manual updates are patches; explicit null clears that manual override.
        """
        if source not in WELLNESS_PRIORITY: raise ValueError('unsupported source')
        checked=[validate(r,'wellness') for r in records]
        with (self.db if _commit else nullcontext()):
            for row in checked:
                day=row['date']
                snapshots={r[0]:json.loads(r[1]) for r in self.db.execute('SELECT source,payload FROM wellness_sources WHERE day=?',(day,))}
                # Preserve pre-v2 local records conservatively as legacy manual input.
                if not snapshots:
                    old=self.db.execute("SELECT payload FROM records WHERE kind='wellness' AND key=?",(day,)).fetchone()
                    if old:
                        snapshots['manual']=json.loads(old[0])
                        self.db.execute('INSERT INTO wellness_sources VALUES(?,?,?)',(day,'manual',old[0]))
                incoming=dict(snapshots.get(source,{})) if source=='manual' else {}
                incoming.update(row)
                snapshots[source]=incoming
                self.db.execute('INSERT INTO wellness_sources VALUES(?,?,?) ON CONFLICT(day,source) DO UPDATE SET payload=excluded.payload',(day,source,json.dumps(incoming,allow_nan=False)))
                merged,_=merge_wellness(snapshots,day)
                validate(merged,'wellness')
                self.db.execute("INSERT INTO records VALUES('wellness',?,?) ON CONFLICT(kind,key) DO UPDATE SET payload=excluded.payload",(day,json.dumps(merged,allow_nan=False)))
        return len(checked)
    def wellness_provenance(self):
        days={}
        for day,source,payload in self.db.execute('SELECT day,source,payload FROM wellness_sources ORDER BY day'):
            days.setdefault(day,{})[source]=json.loads(payload)
        results=[]
        for day,sources in days.items():
            _,selected=merge_wellness(sources,day)
            conflicts=[]
            for field in WELLNESS_FIELDS-{'date'}:
                values=[row[field] for row in sources.values() if row.get(field) is not None]
                if values and any(value!=values[0] for value in values[1:]):
                    conflicts.append(field)
            results.append({'date':day,'sources':sources,'selected_sources':selected,
                            'conflict_fields':sorted(conflicts),
                            'policy':'manual_non_null_priority; automatic sleep session and HRV groups kept together',
                            'source_priority':list(WELLNESS_PRIORITY)})
        return results
    def proposal(self,plan):
        import hashlib
        payload=json.dumps(plan,sort_keys=True,ensure_ascii=False,allow_nan=False)
        ident=hashlib.sha256(payload.encode()).hexdigest()
        with self.db: self.db.execute('INSERT OR IGNORE INTO proposals VALUES(?,?,?)',(ident,payload,'proposed'))
        row=self.db.execute('SELECT payload,status FROM proposals WHERE id=?',(ident,)).fetchone()
        if row[0]!=payload: raise RuntimeError('proposal readback failed')
        item={'id':ident,'status':row[1],'plan':json.loads(row[0]),'external_write_enabled':False}
        return decorate_proposals([item])[0]
    def proposals(self):
        return decorate_proposals([{'id':r[0],'plan':json.loads(r[1]),'status':r[2]} for r in self.db.execute('SELECT id,payload,status FROM proposals ORDER BY rowid')])
    def coach_blocks(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT payload FROM coach_blocks ORDER BY rowid")]

    def active_coach(self):
        row=self.db.execute("SELECT payload FROM coach_blocks WHERE status='active'").fetchone()
        return json.loads(row[0]) if row else None

    def coach_block(self, ident):
        row=self.db.execute("SELECT payload FROM coach_blocks WHERE id=?",(ident,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_coach(self, block):
        # Revision insert and current state are atomic; duplicate revisions expose
        # stale writes instead of silently losing another client update.
        revision=block["revision"]+1
        updated={**block,"revision":revision}
        payload=json.dumps(updated,ensure_ascii=False,allow_nan=False,sort_keys=True)
        with self.db:
            self.db.execute("INSERT INTO coach_revisions VALUES(?,?,?)",(block["id"],revision,payload))
            self.db.execute("INSERT INTO coach_blocks VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,payload=excluded.payload",
                            (block["id"],block["status"],payload))
        block["revision"]=revision

    def close(self): self.db.close()

    def get_proposal(self, proposal_id):
        if not isinstance(proposal_id,str) or not proposal_id or len(proposal_id)>200: raise ValueError('invalid proposal_id')
        row=self.db.execute('SELECT id,payload,status FROM proposals WHERE id=?',(proposal_id,)).fetchone()
        return decorate_proposals([{'id':row[0],'plan':json.loads(row[1]),'status':row[2]}])[0] if row else None
    def prune_proposals(self, confirm=False):
        """Delete local drafts that are expired or superseded. Local DB only.

        Superseded is checked first so a draft that is both is reported once, by the
        more specific reason. Nothing here touches a remote calendar.
        """
        items=self.proposals()
        reasons={}
        doomed=[]
        for item in items:
            if item.get('superseded_by'):
                reasons[item['id']]='superseded'
                doomed.append(item['id'])
            elif item.get('expired') is True:
                reasons[item['id']]='expired'
                doomed.append(item['id'])
        if confirm and doomed:
            with self.db:
                self.db.executemany('DELETE FROM proposals WHERE id=?',[(ident,) for ident in doomed])
        return {'dry_run':not confirm,'would_delete':len(doomed),
                'deleted':len(doomed) if confirm else 0,
                'kept':len(items)-len(doomed),'reasons':reasons}

    def proposal_page(self, limit=20, after=0):
        # Keyset cursor bounds rows decoded and avoids OFFSET work on large tables.
        if type(limit) is not int or not 1<=limit<=100: raise ValueError('limit must be 1..100')
        if type(after) is not int or after<0 or after>9223372036854775807: raise ValueError('invalid after cursor')
        rows=self.db.execute('SELECT rowid,id,payload,status FROM proposals WHERE rowid>? ORDER BY rowid LIMIT ?',(after,limit+1)).fetchall()
        page=rows[:limit]
        return {'items':decorate_proposals([{'id':r[1],'plan':json.loads(r[2]),'status':r[3]} for r in page]),
                'next_cursor':page[-1][0] if len(rows)>limit else None,'has_more':len(rows)>limit,
                'scanned':len(rows),'limit':limit}
