"""Optional official MCP SDK stdio server. No external mutation tools exposed."""
import os
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from .service import Service
from .icu import ICUError
from .evidence import AGENT_WORKFLOW_PROMPT

COMPACT_USAGE = '\nFor compact responses opt into detail=summary. Default full responses preserve existing clients. List drafts with limit=20, after=next_cursor, detail=summary; retrieve one with get_proposal. To expand cached analysis use analyze(detail=full), not another refresh solely for formatting. Summary is not approval and does not remove evidence limitations.'

mcp = FastMCP('Indoor Cycling Coach', instructions=AGENT_WORKFLOW_PROMPT + COMPACT_USAGE)
_service = None

def call(name, arguments):
    global _service
    try:
        if _service is None:
            _service=Service(os.environ.get('INDOOR_COACH_DB',str(Path.home()/'.indoor-coach'/'coach.sqlite3')))
        return _service.call(name,arguments)
    except ICUError as exc:
        return {'error':exc.as_dict()}
    except Exception:
        # Never expose raw connector exceptions or submitted records to SDK logs.
        return {'error':'Operation failed. Check schema, date range, or local configuration. No external write performed.'}

@mcp.prompt()
def evidence_first_review() -> str:
    """Data-first workflow: inspect authorized zones and comparable history before advice."""
    return AGENT_WORKFLOW_PROMPT + COMPACT_USAGE

@mcp.prompt()
def coach_protocol() -> str:
    """The current evidence-first coaching protocol, with its version marker."""
    from .evidence import PROTOCOL_VERSION
    return f"[{PROTOCOL_VERSION}]\n" + AGENT_WORKFLOW_PROMPT + COMPACT_USAGE

@mcp.tool()
def daily_coach(as_of: str, refresh: bool = True, ftp: float | None = None, include_mi: bool = True,
                device: str | None = None, timezone: str | None = None, detail: str = "human") -> dict:
    """Start here for daily advice. Refresh authorized ICU and configured Mi sources, review rides and feedback, keep ICU appointments fixed and fill the remaining week with local suggestions. Includes sleep timing, per-ride fueling and difficulty review. No calendar writes or draft saves. refresh=false is offline. detail=summary for compact JSON, full for evidence."""
    return call("daily_coach", locals())

@mcp.tool()
def record_feedback(as_of: str, text: str = "", activity_id: str | None = None, ride_date: str | None = None,
                    event_id: int | None = None, session_id: str | None = None, outcome: str | None = None,
                    feedback: dict | None = None) -> dict:
    """Record an actual athlete report locally. Supply explicit dates/IDs and only athlete-stated fields (rpe, difficulty, limiter, work_completed, recovery with recovery_date). Use an event or session with explicit outcome for compliance. An activity alone cannot confirm a prescription. Optional observations: pre_ride_meal=fasted/missed_meal/fed, during_carbs_g, during_fluids_ml, hunger, thirst, heat, leg_fatigue, gi_discomfort, sports_drink. Prefer literal free text. Never infer intake from workout advice. If ambiguous present returned candidates. A current recovery check needs no ride."""
    return call("record_feedback", locals())

@mcp.tool()
def prepare_analysis(as_of: str, ftp: float | None = None, target_id: str | None = None, history_days: int = 28, refresh: bool = True, detail: str = "full") -> dict:
    """Detailed ICU-only analysis. history_days controls retrieval, with a 7-day reference. Optionally refresh existing calendar workouts (history window through as_of+7), authorized activities/wellness and current Ride indoor FTP (unless explicitly supplied). Inspect saved activity HR zones and comparable history. No live HR settings or streams are returned. detail=summary omits repeated instructions and full histories."""
    return call('prepare_analysis',{'as_of':as_of,'ftp':ftp,'target_id':target_id,'history_days':history_days,'refresh':refresh,'detail':detail})

@mcp.tool()
def import_activities(records: list[dict]) -> dict:
    """Save normalized activities locally; does not upload or change remote accounts."""
    return call('import_activities',{'records':records})

@mcp.tool()
def import_training_days(records: list[dict]) -> dict:
    """Declare indoor-cycling day completeness: [{date: YYYY-MM-DD, status: complete|rest|unknown}].
    complete means all indoor rides for that date are logged; rest explicitly means none.
    Never infer rest from missing uploads. Local only; does not create activity or wellness values."""
    return call('import_training_days',{'records':records})

@mcp.tool()
def import_wellness(records: list[dict]) -> dict:
    """Save user-provided daily wellness locally. Missing data must be null or omitted."""
    return call('import_wellness',{'records':records})

@mcp.tool()
def import_baseline(record: dict) -> dict:
    """Save manual prior-seven-day summary with period_start/end and sample_count."""
    return call('import_baseline',{'record':record})

@mcp.tool()
def sync_mifitness(days: int = 7, device: str = "Xiaomi Smart Band 11",
                   as_of: str | None = None, cloud: bool = True,
                   timezone: str = "Asia/Shanghai") -> dict:
    """Import Mi Fitness into distinct local/cloud snapshots; preserve manual overrides.
    as_of ends the requested date range; cloud=false reads only the local SQLite.
    Timestamps use timezone and sleep belongs to wake date. Source failures and
    partial imports are explicit. Reuses the connector's existing local login."""
    return call('sync_mifitness',{'days':days,'device':device,'as_of':as_of,
                                'cloud':cloud,'timezone':timezone})

@mcp.tool()
def data_health() -> dict:
    """Report the age of Mi Fitness sleep data, the newest usable wellness day, and the latest Intervals.icu sync status. Use it to separate "no data" from "the sync has been failing"."""
    return call('data_health',{})

@mcp.tool()
def sync_icu(oldest: str, newest: str) -> dict:
    """Read authorized Intervals.icu records into local SQLite. Dates YYYY-MM-DD. Requires local environment credentials; never pass key in arguments."""
    return call('sync_icu',{'oldest':oldest,'newest':newest})

@mcp.tool()
def analyze(as_of: str, ftp: float | None = None, detail: str = "full", history_days: int = 7) -> dict:
    """Review cached evidence offline. Start daily training questions with daily_coach. Explicit indoor FTP overrides an eligible cached value. history_days sets the personal-reference window ending the day before as_of (3..90). detail=human returns a Markdown report for people; summary/full stay JSON."""
    return call('analyze',{'as_of':as_of,'ftp':ftp,'detail':detail,'history_days':history_days})

@mcp.tool()
def propose_plan(as_of: str, ftp: float | None = None, protocol: str | None = None, detail: str = "full") -> dict:
    """Save a seven-day local draft. Keep every cached ICU workout fixed and schedule only the remaining budget on open dates. Refresh with daily_coach first. Exports exclude original ICU events. protocol picks auto (default), conservative, short_intervals, sweet_spot or threshold. Auto grades measured 28-day history and current recovery to choose fixed entry/standard work. Individual missing fields do not automatically cancel quality; wholly unavailable current recovery, persistent corroborated concerns or explicit symptoms can. Inspect recovery_assessment: an isolated daily signal does not cut the week; trends, sleep, HRV/RHR and dated subjective reports guide separate daily and remaining-week decisions. Uses saved availability, load, spacing and work-fraction constraints; inspect quality_assessment and planned_intensity. Targets may be unmet; inspect planning_limits and constraint_reasons. detail=human returns a Markdown plan for people. Use preview_icu for export; external execution requires independent user CLI."""
    return call('propose_plan',{'as_of':as_of,'ftp':ftp,'protocol':protocol,'detail':detail})

@mcp.tool()
def analyze_trends(as_of: str, weeks: int = 4, ftp: float | None = None) -> dict:
    """Bounded-window, source/device/type-partitioned associations: cycling load to next-day recovery and sleep to wake-day HRV/resting HR. Includes saved HR-zone groups, full-week TSS monotony, descriptive NP/HR and elapsed-time decoupling; no fitness or causal inference. Read-only, no network. Requires synced streams for decoupling."""
    return call('analyze_trends',{'as_of':as_of,'weeks':weeks,'ftp':ftp})

@mcp.tool()
def sync_streams(oldest: str, newest: str, max_activities: int = 8) -> dict:
    """Fetch per-sample Intervals.icu streams (time/watts/heartrate) for recent activities, with native elapsed times. Refreshes legacy downsampled caches. Needed before decoupling analysis; writes local cache only."""
    return call('sync_streams',{'oldest':oldest,'newest':newest,'max_activities':max_activities})

@mcp.tool()
def set_goal(goal: dict) -> dict:
    """Replace saved preferences for sustainable power / W/kg improvement: {type?: ftp (default; existing labels accepted as context only), target_ftp_w?:30..700, target_date?, sleep_target_hours?:6..12, weekly_hours?, weekly_sessions?, availability?: {ISO weekday string 1..7: minutes}, max_session_minutes?, max_weekly_increase_pct?:0..20, preferred_protocol?:auto|conservative|short_intervals|sweet_spot|threshold, target_wkg?, note?}. Unlisted availability weekdays are unavailable. All preferences are optional; target gaps and dates never automatically prescribe intensity or weight loss. Without a numeric target, use the common power-improvement direction. Local only."""
    return call('set_goal',{'goal':goal})

@mcp.tool()
def get_icu_workouts(oldest: str, newest: str, refresh: bool = True, detail: str = "full") -> dict:
    """Read existing ICU calendar WORKOUT courses, using only GET. Returns dates, names, planned duration/load, platform activity pairing and native nested workout_doc steps with original units and ICU-resolved targets. refresh=false reads the last credential-scoped snapshot, explicitly reporting missing/failed/uncovered windows. No remote course creation/update/deletion; plans never become completed activity or progression credit. detail=human displays courses and steps; summary omits steps."""
    return call('get_icu_workouts',{'oldest':oldest,'newest':newest,'refresh':refresh,'detail':detail})

@mcp.tool()
def get_goal() -> dict:
    """Read the stored athlete goal. Local only."""
    return call('get_goal',{})

@mcp.tool()
def list_proposals(limit: int | None = None, after: int | None = None, detail: str = "full") -> list | dict:
    """Read drafts, never execution state. Omit limit/after for legacy full list; use limit=20 and detail=summary for bounded pages, then get_proposal for a selected draft."""
    args={'detail':detail}
    if limit is not None: args['limit']=limit
    if after is not None: args['after']=after
    return call('list_proposals',args)

@mcp.tool()
def get_proposal(proposal_id: str, detail: str = "full") -> dict:
    """Read one draft by ID with provenance protection. Full details by default."""
    return call('get_proposal',{'proposal_id':proposal_id,'detail':detail})

@mcp.tool()
def prune_proposals(confirm: bool = False) -> dict:
    """Delete local drafts that are expired or superseded. Dry run by default; pass confirm=true to actually delete. Local SQLite only, never a remote calendar."""
    return call('prune_proposals',{'confirm':confirm})

@mcp.tool()
def preview_icu(proposal_id: str, account: str, timezone: str, ftp: float | None = None, selection: str = 'next') -> dict:
    """Read-only minimal export, never approval or execution. Save result JSON for independent user review."""
    return call('preview_icu', {'proposal_id':proposal_id,'account':account,'timezone':timezone,'ftp':ftp,'selection':selection})

def main(): mcp.run(transport='stdio')




@mcp.tool()
def start_coaching(proposal_id: str, as_of: str, weeks: int = 4) -> dict:
    """Activate the athlete's chosen draft locally. A block persists goals, sessions and revisions; only the current week is prescribed."""
    return call('start_coaching',{'proposal_id':proposal_id,'as_of':as_of,'weeks':weeks})

@mcp.tool()
def coach_review(as_of: str, ftp: float | None = None, detail: str = "full") -> dict:
    """Ongoing coach context: current plan, candidate ride matches, actual execution, athlete feedback, next-dose decision and unresolved questions. Read-only."""
    return call('coach_review',{'as_of':as_of,'ftp':ftp,'detail':detail})

@mcp.tool()
def record_training(session_id: str, as_of: str, outcome: str | None = None,
                    activity_id: str | None = None, feedback: dict | None = None) -> dict:
    """Confirm completed/substituted/skipped/unconfirmed. feedback: rpe 0..10, work_completed all/partial/none/unknown, difficulty easy/about_right/too_hard, limiter none/time/equipment/fatigue/illness/pain/other, recovery recovered/normal_tired/not_recovered with recovery_date after actual ride, notes, workout_start_s (confirmed elapsed-time anchor only). Never infer or fabricate subjective feedback."""
    return call('record_training',{'session_id':session_id,'as_of':as_of,'outcome':outcome,'activity_id':activity_id,'feedback':feedback})


@mcp.tool()
def record_course_feedback(event_id: int, as_of: str, outcome: str,
                           activity_id: str | None = None, feedback: dict | None = None) -> dict:
    """Record completed/substituted/skipped for an existing ICU course, with only athlete-stated feedback. No local block needed. feedback supports rpe, work_completed, difficulty, limiter, dated recovery, notes and confirmed workout_start_s. Does not modify activity data or remote courses."""
    return call('record_course_feedback',{'event_id':event_id,'as_of':as_of,'outcome':outcome,
                                         'activity_id':activity_id,'feedback':feedback})

@mcp.tool()
def update_coaching(as_of: str, ftp: float | None = None, apply: bool = False, detail: str = "full") -> dict:
    """Preview remaining-week/next-week adaptation. apply=true persists a local revision; completed and past sessions stay intact. No catch-up of missed work or external calendar write."""
    return call('update_coaching',{'as_of':as_of,'ftp':ftp,'apply':apply,'detail':detail})

@mcp.tool()
def end_coaching(as_of: str, reason: str) -> dict:
    """End the active block with a review reason; preserve all local prescriptions and revision history."""
    return call('end_coaching',{'as_of':as_of,'reason':reason})

@mcp.tool()
def record_checkin(as_of: str, recovery: str, limiter: str = "none", notes: str = "") -> dict:
    """Record only the athlete's stated current recovery: recovered/normal_tired/not_recovered; limiter none/fatigue/illness/pain. Separate from objective wellness; usable before the first prescribed session."""
    return call('record_checkin',{'as_of':as_of,'recovery':recovery,'limiter':limiter,'notes':notes})

if __name__ == '__main__':
    main()
