"""Synthetic recovery trajectories, never personal goals or health records."""
from copy import deepcopy
from datetime import date, timedelta
import unittest

from indoor_coach.analysis import analyze
from indoor_coach import coaching
from indoor_coach.planning import recommend, QUALITY
from indoor_coach.projection import project, human_plan, proposal_summary
from indoor_coach.recovery import assess
from indoor_coach.service import Service
from indoor_coach.store import Store
from test_quality_planning import DAY, GOAL, analysis as foundation


def stamp(age=0):
    return (DAY-timedelta(days=age)).isoformat()


def rows(changes=None):
    changes = changes or {}
    return [{"date":stamp(age), "device":"synthetic-band", "hrv_type":"RMSSD",
             "sleep_hours":8, "hrv_ms":60, "resting_hr_bpm":50, **changes.get(age,{})}
            for age in range(9,-1,-1)]


def analysis(changes=None):
    a = analyze([], rows(changes), as_of=stamp(), ftp=200)
    base = foundation()
    a.update(training_history=base["training_history"], data_review={"issues":[]},
             ftp_basis={"watts":200,"source":"manual"})
    return a


def feedback(age, recovery="not_recovered", limiter="fatigue"):
    return {"date":stamp(age), "status":"caution" if recovery=="not_recovered" or limiter!="none" else "reported_recovered",
            "reports":[{"date":stamp(age),"recovery":recovery,"limiter":limiter}]}


def subjective(a, *reports):
    a["subjective_history"] = list(reports)
    a["subjective_recovery"] = next((r for r in reports if r["date"]==stamp()),None)
    return a


def persistent():
    return analysis({age:{"resting_hr_bpm":59,"sleep_hours":6} for age in (0,1,2)})


class RecoveryDecisionTests(unittest.TestCase):
    def test_isolated_rhr_preserves_week_and_conditional_quality(self):
        normal = recommend(analysis(),goal=GOAL)
        a = analysis({0:{"resting_hr_bpm":59}})
        p = recommend(a,goal=GOAL)
        self.assertEqual(p["recovery_assessment"]["state"],"isolated_signal")
        self.assertEqual(p["recovery_assessment"]["persistent_fields"],[])
        self.assertEqual(p["planned_minutes"], normal["planned_minutes"])
        self.assertEqual(p["quality_work_minutes"],normal["quality_work_minutes"])
        self.assertFalse(p["planning_limits"]["recovery_adjustment"]["applied"])
        self.assertIn("孤立波动",human_plan({"plan":p}))
        self.assertEqual(proposal_summary({"plan":p})["plan"]["recovery_assessment"],p["recovery_assessment"])
        summary = project("analyze",a,"summary")
        self.assertEqual(summary["recovery_assessment"]["state"],"isolated_signal")
        self.assertEqual(summary["recovery_trends"],a["recovery_trends"])

    def test_normalized_today_does_not_keep_prior_episode_active(self):
        a=analysis({age:{"resting_hr_bpm":59,"sleep_hours":6} for age in (1,2)})
        r=assess(a,DAY)
        self.assertEqual(r["state"],"no_current_concern")
        self.assertEqual(set(r["improving_fields"]),{"sleep_hours","resting_hr_bpm"})
        self.assertEqual(r["weekly_factor"],1)

    def test_single_persistent_domain_defers_quality_without_weekly_cut(self):
        for change in ({"resting_hr_bpm":59},{"resting_hr_bpm":59,"hrv_ms":40}):
            with self.subTest(change=change):
                a=analysis({age:change for age in (0,1,2)})
                p=recommend(a,goal=GOAL)
                self.assertEqual(p["recovery_assessment"]["persistent_domains"],["autonomic"])
                self.assertEqual(p["recovery_assessment"]["weekly_factor"],1)
                self.assertEqual(p["quality_work_minutes"],16)
                self.assertTrue(all(w["date"] >= stamp(-2) for w in p["week_plan"] if w["kind"] in QUALITY))
                self.assertEqual(p["planned_minutes"],recommend(analysis(),goal=GOAL)["planned_minutes"])

    def test_multiple_domains_one_day_are_acute_not_persistent(self):
        p=recommend(analysis({0:{"resting_hr_bpm":59,"sleep_hours":6}}),goal=GOAL)
        self.assertEqual(p["recovery_assessment"]["state"],"acute_concern")
        self.assertIn(p["week_plan"][0]["kind"],("easy","rest"))
        self.assertEqual(p["recovery_assessment"]["weekly_factor"],1)
        self.assertEqual(p["quality_work_minutes"],16)

    def test_acute_concern_also_adjusts_next_day_without_quality_requested(self):
        p=recommend(subjective(analysis(),feedback(0)),goal=GOAL,protocol="conservative")
        self.assertEqual(p["quality_work_minutes"],0)
        self.assertIn(p["week_plan"][0]["kind"],("easy","rest"))
        self.assertEqual(p["recovery_assessment"]["weekly_factor"],1)

    def test_persistent_independent_domains_reduce_and_pause(self):
        a=persistent()
        # A rolling baseline includes part of the episode; frozen prior days do not.
        self.assertNotIn("resting_hr_bpm",a["caution_flags"])
        self.assertEqual(a["recovery_trends"]["metrics"]["resting_hr_bpm"]["baseline"]["mean"],50)
        p=recommend(a,goal=GOAL)
        self.assertEqual(p["recovery_assessment"]["state"],"persistent_corroboration")
        self.assertEqual(p["quality_work_minutes"],0)
        self.assertEqual(p["planned_minutes"],135)
        self.assertEqual(p["recovery_assessment"]["weekly_factor"],.75)
        self.assertTrue(all(w["kind"] in ("easy","rest") for w in p["week_plan"]))
        self.assertIn("75%",human_plan({"plan":p}))

    def test_subjective_dates_distinguish_one_bad_day_and_repeated_reports(self):
        for reports,factor,state in (([feedback(0)],1,"acute_concern"),
                                     ([feedback(1),feedback(0)],.85,"persistent_subjective"),
                                     ([feedback(0),feedback(0)],1,"acute_concern"),
                                     ([feedback(1),feedback(0,"recovered","none")],1,"no_current_concern")):
            with self.subTest(state=state,reports=reports):
                p=recommend(subjective(analysis(),*reports),goal=GOAL)
                self.assertEqual(p["recovery_assessment"]["state"],state)
                self.assertEqual(p["recovery_assessment"]["weekly_factor"],factor)
                self.assertEqual(p["quality_work_minutes"]>0,factor==1)

    def test_subjective_and_objective_persistence_support_reduction(self):
        a=analysis({age:{"resting_hr_bpm":59} for age in (0,1)})
        self.assertEqual(assess(subjective(a,feedback(0)),DAY)["weekly_factor"],.85)
        self.assertEqual(assess(subjective(a,feedback(0),feedback(1)),DAY)["weekly_factor"],.75)

    def test_symptoms_cannot_be_cancelled_by_good_hrv_or_recovered_word(self):
        for symptom in ("illness","pain"):
            a=subjective(analysis({0:{"hrv_ms":90}}),feedback(0,"recovered",symptom))
            p=recommend(a,goal=GOAL)
            self.assertEqual(p["recovery_assessment"]["state"],"symptoms")
            self.assertEqual(p["quality_work_minutes"],0)
            self.assertEqual(p["next_workout"]["kind"],"rest")
            self.assertEqual(p["recovery_assessment"]["weekly_factor"],1)

    def test_missing_current_and_stale_values_do_not_reduce_volume(self):
        for a in (analysis({0:{"resting_hr_bpm":None,"hrv_ms":None,"sleep_hours":None}}),
                  {**persistent(),"data_age_days":1}):
            p=recommend(a,goal=GOAL)
            self.assertEqual(p["recovery_assessment"]["state"],"insufficient_current")
            self.assertEqual(p["recovery_assessment"]["weekly_factor"],1)
            self.assertEqual(p["quality_work_minutes"],0)

    def test_missing_middle_day_is_unknown_not_normal(self):
        a=analysis({0:{"resting_hr_bpm":59},1:{"resting_hr_bpm":None},2:{"resting_hr_bpm":59}})
        t=a["recovery_trends"]["metrics"]["resting_hr_bpm"]
        self.assertEqual(t["missing_dates"],[stamp(1)])
        self.assertEqual(len(t["observations"]),2)
        self.assertIn("resting_hr_bpm",a["recovery_assessment"]["persistent_fields"])

    def test_conflicted_current_metric_does_not_vote(self):
        a=persistent()
        a["data_review"]={"issues":[{"code":"source_conflicts","evidence":[{"date":stamp(),"fields":["sleep_hours"]}]}]}
        r=assess(a,DAY)
        self.assertEqual(r["persistent_domains"],["autonomic"])
        self.assertEqual(r["weekly_factor"],1)

    def test_current_device_switch_does_not_join_prior_baseline(self):
        s=Service(":memory:")
        self.addCleanup(s.store.close)
        s.store.save_wellness(rows({0:{"device":"new-band","resting_hr_bpm":59,"sleep_hours":6}}),"mifitness_local")
        a=s.call("analyze",{"as_of":stamp(),"ftp":200})
        for metric in a["recovery_trends"]["metrics"].values():
            self.assertEqual(metric["baseline"]["sample_count"],0)
        self.assertEqual(a["recovery_assessment"]["weekly_factor"],1)

    def test_future_values_do_not_change_trajectory(self):
        a=analyze([],rows()+[{"date":stamp(-1),"device":"synthetic-band","resting_hr_bpm":100}],
                  as_of=stamp(),ftp=200)
        self.assertEqual(a["recovery_trends"],analysis()["recovery_trends"])

    def test_dated_reports_from_store_feed_analysis_without_fabricating_wellness(self):
        s=Service(":memory:")
        self.addCleanup(s.store.close)
        s.store.save_wellness(rows(),"mifitness_local")
        before=deepcopy(s.store.records("wellness"))
        for age in (1,0):
            s.call("record_checkin",{"as_of":stamp(age),"recovery":"not_recovered","limiter":"fatigue"})
        a=s.call("analyze",{"as_of":stamp(),"ftp":200})
        self.assertEqual(a["recovery_assessment"]["state"],"persistent_subjective")
        self.assertEqual(s.store.records("wellness"),before)

    def test_difficult_old_session_does_not_veto_all_future_quality(self):
        p=recommend(analysis(),goal=GOAL,coaching={"decision":"hold","reason":"recovery_or_symptom_concern","concern_type":"fatigue"})
        self.assertEqual(p["quality_work_minutes"],16)
        self.assertEqual(p["recovery_assessment"]["weekly_factor"],1)
        self.assertTrue(all(w["date"] >= stamp(-2) for w in p["week_plan"] if w["kind"] in QUALITY))


    def test_normal_tired_and_effort_rating_do_not_mean_persistent_fatigue(self):
        a=analysis()
        a["subjective_recovery"]={"date":stamp(),"status":"normal_tired",
                                  "reports":[{"rpe":9,"recovery":"normal_tired"}]}
        self.assertEqual(assess(a,DAY)["state"],"no_current_concern")

    def test_same_source_hidden_snapshots_supply_frozen_reference(self):
        s=Service(":memory:")
        self.addCleanup(s.store.close)
        s.store.save_wellness(rows({0:{"resting_hr_bpm":59}}),"mifitness_local")
        s.store.save_wellness([{"date":stamp(age),"device":"manual-label","resting_hr_bpm":90}
                              for age in range(1,10)],"manual")
        a=s.call("analyze",{"as_of":stamp(),"ftp":200})
        t=a["recovery_trends"]["metrics"]["resting_hr_bpm"]
        self.assertEqual(t["baseline"]["sample_count"],7)
        self.assertEqual(t["baseline"]["mean"],50)
        self.assertEqual(t["baseline"]["series"]["source"],"mifitness_local")
        self.assertEqual([o["value"] for o in t["observations"]],[50,50,59])
        self.assertEqual(a["recovery_assessment"]["state"],"isolated_signal")

    def test_current_report_is_not_reused_as_tomorrow_recovery(self):
        a=subjective(analysis(),feedback(0))
        tomorrow=DAY+timedelta(days=1)
        r=assess(a,tomorrow)
        self.assertEqual(r["state"],"insufficient_current")
        self.assertIsNone(r["subjective"]["current"])
        self.assertEqual(r["weekly_factor"],1)


class RecoveryRevisionTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        self.addCleanup(self.store.close)
        p=recommend(analysis(),goal=GOAL)
        p.update(ftp_basis={"watts":200},data_review={"issues":[]})
        # Block starts on the observation day; three past days are never prescribed retroactively.
        self.block=coaching.start(self.store,self.store.proposal(p),stamp())

    def test_dated_post_training_recovery_does_not_reuse_training_limiter(self):
        session=self.store.active_coach()["weeks"][0]["sessions"][0]
        done=session["prescription"]["date"]
        tomorrow=(date.fromisoformat(done)+timedelta(days=1)).isoformat()
        self.store.put_many("activity",[{"id":"post","date":done,"source":"UPLOAD","sport":"VirtualRide",
                                       "indoor":True,"duration_s":3600,"normalized_power_w":130}])
        coaching.record(self.store,session["id"],tomorrow,activity_id="post",outcome="completed",
                        feedback={"rpe":9,"limiter":"fatigue","recovery":"recovered","recovery_date":tomorrow})
        history=coaching.subjective_history(self.store,tomorrow)
        self.assertEqual(history[-1]["status"],"reported_recovered")
        self.assertEqual(history[-1]["reports"][0]["training_limiter"],"fatigue")
        self.assertNotIn("limiter",history[-1]["reports"][0])
        coaching.end(self.store,tomorrow,"synthetic review completed")
        self.assertEqual(coaching.subjective_history(self.store,tomorrow),history)

    def test_initial_reduction_can_be_reassessed_without_locking_in_reduced_cap(self):
        store=Store(":memory:")
        self.addCleanup(store.close)
        p=recommend(persistent(),goal=GOAL)
        p.update(ftp_basis={"watts":200},data_review={"issues":[]})
        coaching.start(store,store.proposal(p),stamp())
        restored=coaching.update(store,analysis(),stamp(),GOAL,apply=True)
        self.assertEqual(restored["plan"]["planned_minutes"],180)
        self.assertGreater(restored["plan"]["quality_work_minutes"],0)
        self.assertFalse(coaching.update(store,analysis(),stamp(),GOAL,apply=True)["applied"])

    def test_repeated_reduction_is_idempotent_then_recovery_restores_future_work(self):
        first=coaching.update(self.store,persistent(),stamp(),GOAL,apply=True)
        self.assertEqual(first["plan"]["planned_minutes"],135)
        second=coaching.update(self.store,persistent(),stamp(),GOAL,apply=True)
        self.assertFalse(second["applied"])
        self.assertEqual(first["plan"],second["plan"])
        restored=coaching.update(self.store,analysis(),stamp(),GOAL,apply=True)
        self.assertEqual(restored["plan"]["planned_minutes"],180)
        self.assertGreater(restored["plan"]["quality_work_minutes"],0)

    def test_remaining_reduction_keeps_completed_work(self):
        block=self.store.active_coach()
        session=block["weeks"][0]["sessions"][0]
        stamp_done=session["prescription"]["date"]
        self.store.put_many("activity",[{"id":"done","date":stamp_done,"source":"UPLOAD","sport":"VirtualRide",
                                       "indoor":True,"duration_s":3600,"normalized_power_w":130}])
        coaching.record(self.store,session["id"],stamp_done,activity_id="done",outcome="completed")
        original=deepcopy(self.store.active_coach()["weeks"][0]["sessions"][0])
        a=persistent()
        offset=(date.fromisoformat(stamp_done)-DAY).days
        # Shift every trajectory date consistently; no arbitrary stale-flag override.
        a["as_of"]=stamp_done
        a["recovery_trends"]["as_of"]=stamp_done
        for metric in a["recovery_trends"]["metrics"].values():
            for observation in metric["observations"]:
                observation["date"]=(date.fromisoformat(observation["date"])+timedelta(days=offset)).isoformat()
        first=coaching.update(self.store,a,stamp_done,GOAL,apply=True)
        self.assertEqual(first["plan"]["planning_limits"]["recovery_adjustment"]["unadjusted_allocation_minutes"],120)
        self.assertEqual(first["plan"]["planned_minutes"],90)
        self.assertEqual(self.store.active_coach()["weeks"][0]["sessions"][0],original)
        self.assertFalse(coaching.update(self.store,a,stamp_done,GOAL,apply=True)["applied"])

    def test_elapsed_unconfirmed_session_is_reserved_and_not_caught_up(self):
        first=self.store.active_coach()["weeks"][0]["sessions"][0]
        current=first["prescription"]["date"]
        a=analysis()
        a["as_of"]=current
        a.pop("recovery_trends")
        out=coaching.update(self.store,a,current,GOAL)
        reserved=first["prescription"]["duration_minutes"]
        self.assertEqual(out["changes"]["budget"]["reserved_past_or_skipped_minutes"],reserved)
        self.assertLessEqual(out["plan"]["planned_minutes"],180-reserved)
        self.assertNotIn(current,[w["date"] for w in out["plan"]["week_plan"] if w["kind"]!="rest"])
