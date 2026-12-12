"""Synthetic coaching workflows; no personal goals or actual activity records."""
from copy import deepcopy
from datetime import date, timedelta
import tempfile
import unittest

from indoor_coach import coaching
from indoor_coach.planning import recommend, workout
from indoor_coach.service import Service
from indoor_coach.store import Store
from test_protocols import clean_analysis

DAY = "2040-05-01"
GOAL = {"type": "general", "weekly_hours": 4, "weekly_sessions": 3}


def analysis(day=DAY):
    result = clean_analysis(day)
    result.update(ftp_basis={"watts": 200, "source": "manual"},
                  data_review={"recommendation_permission": "provisional"})
    return result


def plan(day=DAY):
    p = recommend(analysis(day), 200, day, goal=GOAL, protocol="sweet_spot")
    p["ftp_basis"] = {"watts": 200}
    p["data_review"] = {"recommendation_permission": "provisional"}
    return p


def ride(ident, day, minutes=60, power=160):
    return {"id": ident, "date": day, "source": "UPLOAD", "sport": "VirtualRide",
            "indoor": True, "duration_s": minutes*60, "normalized_power_w": power}


def successful(day):
    return {"work_completed": "all", "difficulty": "about_right", "rpe": 6,
            "limiter": "none", "recovery": "recovered",
            "recovery_date": (date.fromisoformat(day)+timedelta(days=1)).isoformat()}


def report(day, ident="s", level=0, feedback=None, dose="entry"):
    p = workout(date.fromisoformat(day), "tempo", 200, 60, dose+(f"+{level}" if level else ""))
    return {"session_id": ident, "date": day, "kind": "tempo", "status": "completed",
            "actual": {"date": day, "duration_minutes": 60}, "prescription": p,
            "feedback": feedback or successful(day), "ftp_w": 200,
            "interval_execution": {"status": "ungraded"}}


class CoachingTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.proposal = self.store.proposal(plan())
        self.block = coaching.start(self.store, self.proposal, DAY)
        self.session = self.block["weeks"][0]["sessions"][0]

    def test_activation_idempotent_and_state_survives_reopen(self):
        self.assertEqual(coaching.start(self.store, self.proposal, DAY)["revision"], 1)
        with tempfile.TemporaryDirectory() as td:
            disk = Store(td+"/coach.db")
            proposal = disk.proposal(plan())
            b = coaching.start(disk, proposal, DAY, 3)
            disk.close()
            again = Store(td+"/coach.db")
            self.assertEqual(again.active_coach(), b)
            again.close()

    def test_unique_match_is_candidate_not_completion(self):
        p = self.session["prescription"]
        self.store.put_many("activity", [ride("one", p["date"])])
        r = coaching.review(self.store, analysis(p["date"]), p["date"])
        self.assertEqual(r["sessions"][0]["status"], "match_pending")
        self.assertEqual(r["progression"]["decision"], "initial")
        self.store.put_many("activity", [ride("two", p["date"])])
        r = coaching.review(self.store, analysis(p["date"]), p["date"])
        self.assertEqual(r["sessions"][0]["status"], "ambiguous")

    def test_absence_not_failed_and_preview_does_not_write(self):
        day = self.session["prescription"]["date"]
        r = coaching.review(self.store, analysis(day), day)
        self.assertEqual(r["sessions"][0]["status"], "due_today")
        self.assertEqual(r["next_session"]["date"], day)
        before = self.store.active_coach()
        changed = coaching.update(self.store, analysis(day), day, GOAL)
        self.assertFalse(changed["applied"])
        self.assertEqual(self.store.active_coach(), before)
        self.assertNotIn("failure", str(r["progression"]))

    def test_raw_records_unchanged_completed_prescription_protected(self):
        day = self.session["prescription"]["date"]
        self.store.put_many("activity", [ride("one", day, 80)])
        raw = deepcopy(self.store.records("activity"))
        coaching.record(self.store, self.session["id"], day, activity_id="one", outcome="completed")
        original = deepcopy(self.store.active_coach()["weeks"][0]["sessions"][0])
        result = coaching.update(self.store, analysis(day), day, GOAL, apply=True)
        self.assertTrue(result["applied"])
        saved = self.store.active_coach()
        self.assertEqual(saved["weeks"][0]["sessions"][0], original)
        self.assertEqual(self.store.records("activity"), raw)
        self.assertLessEqual(result["plan"]["planned_minutes"], 240-80)
        self.assertEqual(result["plan"]["quality_work_minutes"], 0)
        self.assertTrue(all(w["date"] <= saved["weeks"][0]["end"] for w in result["plan"]["week_plan"]))
        again = coaching.update(self.store, analysis(day), day, GOAL, apply=True)
        self.assertFalse(again["applied"])
        self.assertEqual(saved["revision"], self.store.active_coach()["revision"])

    def test_reduced_weekly_goal_deducts_already_ridden_minutes(self):
        day = self.session["prescription"]["date"]
        self.store.put_many("activity", [ride("one", day, 80)])
        result = coaching.update(self.store, analysis(day), day, {**GOAL,"weekly_hours":2}, apply=True)
        self.assertLessEqual(result["plan"]["planned_minutes"], 40)
        self.assertIsNotNone(self.store.get_proposal(result["proposal_id"]))

    def test_skipped_due_to_illness_requires_current_recovery_review(self):
        day = self.session["prescription"]["date"]
        coaching.record(self.store, self.session["id"], day, outcome="skipped", feedback={"limiter":"illness"})
        next_day = (date.fromisoformat(day)+timedelta(days=1)).isoformat()
        result = coaching.review(self.store, analysis(next_day), next_day)
        self.assertEqual(result["progression"]["decision"], "hold")
        a = analysis(next_day)
        coaching.checkin(self.store, next_day, "recovered")
        a["subjective_recovery"] = coaching.subjective_context(self.store, next_day)
        self.assertEqual(coaching.review(self.store, a, next_day)["progression"]["decision"], "initial")

    def test_unplanned_ride_deducted_and_missing_sessions_not_caught_up(self):
        day = self.block["weeks"][0]["sessions"][1]["prescription"]["date"]
        self.store.put_many("activity", [ride("extra", day, 130)])
        result = coaching.update(self.store, analysis(day), day, GOAL)
        future = [s for s in self.block["weeks"][0]["sessions"] if s["prescription"]["date"] > day]
        self.assertLessEqual(result["plan"]["planned_minutes"], sum(s["prescription"]["duration_minutes"] for s in future))
        self.assertLessEqual(result["plan"]["planned_minutes"], 240-130)
        self.assertEqual(result["changes"]["budget"]["observed_minutes"], 130)
        self.assertEqual(result["plan"]["quality_work_minutes"], 0)

    def test_binding_requires_eligible_record_and_unique_activity(self):
        day = self.session["prescription"]["date"]
        a = ride("restricted", day)
        a["source"] = "STRAVA"
        self.store.put_many("activity", [a])
        with self.assertRaises(ValueError):
            coaching.record(self.store, self.session["id"], day, activity_id="restricted")
        self.store.put_many("activity", [ride("one", day)])
        coaching.record(self.store, self.session["id"], day, activity_id="one")
        other = self.block["weeks"][0]["sessions"][1]
        with self.assertRaises(ValueError):
            coaching.record(self.store, other["id"], day, activity_id="one")

    def test_feedback_requires_confirmed_session_and_following_date(self):
        day = self.session["prescription"]["date"]
        with self.assertRaises(ValueError):
            coaching.record(self.store, self.session["id"], day, feedback={"rpe": 6})
        self.store.put_many("activity", [ride("one", day)])
        coaching.record(self.store, self.session["id"], day, activity_id="one")
        for fb in ({"rpe": 11}, {"recovery": "recovered"},
                   {"recovery": "recovered", "recovery_date": day},
                   {"invented_score": 5}):
            with self.subTest(fb=fb), self.assertRaises(ValueError):
                coaching.record(self.store, self.session["id"], day, feedback=fb)
        self.assertEqual(self.store.active_coach()["weeks"][0]["sessions"][0]["feedback"], {})

    def test_time_skip_does_not_reduce_capacity(self):
        day = self.session["prescription"]["date"]
        coaching.record(self.store, self.session["id"], day, outcome="skipped", feedback={"limiter": "time"})
        r = coaching.review(self.store, analysis(day), day)
        self.assertEqual(r["sessions"][0]["status"], "skipped")
        self.assertEqual(r["progression"]["decision"], "initial")

    def test_feedback_correction_preserves_revision_history(self):
        day = self.session["prescription"]["date"]
        self.store.put_many("activity", [ride("one", day)])
        coaching.record(self.store, self.session["id"], day, activity_id="one")
        coaching.record(self.store, self.session["id"], day, outcome="unconfirmed")
        self.assertIsNone(self.store.active_coach()["weeks"][0]["sessions"][0]["activity_id"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM coach_revisions").fetchone()[0], 3)

    def test_next_week_keeps_old_sessions_and_block_end_does_not_extend(self):
        old_week = deepcopy(self.store.active_coach()["weeks"][0])
        result = coaching.update(self.store, analysis(old_week["end"]), old_week["end"], GOAL, apply=True)
        self.assertTrue(result["applied"])
        saved = self.store.active_coach()
        self.assertEqual(saved["weeks"][0], old_week)
        self.assertEqual(saved["weeks"][1]["number"], 2)
        result = coaching.update(self.store, analysis(saved["end"]), saved["end"], GOAL, apply=True)
        self.assertFalse(result["applied"])
        ended = coaching.end(self.store, saved["end"], "reviewed outcomes")
        self.assertEqual(ended["status"], "completed")
        self.assertIsNone(self.store.active_coach())
        self.assertIsNotNone(self.store.coach_block(saved["id"]))

    def test_two_weeks_feedback_changes_third_week_dose(self):
        original = []
        for index in range(2):
            block = self.store.active_coach()
            week = block["weeks"][-1]
            q = next(s for s in week["sessions"] if s["prescription"]["kind"] == "tempo")
            day = q["prescription"]["date"]
            ident = f"done-{index}"
            self.store.put_many("activity", [ride(ident, day, q["prescription"]["duration_minutes"])])
            coaching.record(self.store, q["id"], (date.fromisoformat(day)+timedelta(days=1)).isoformat(),
                            activity_id=ident, feedback=successful(day))
            original.append(deepcopy(self.store.active_coach()["weeks"][-1]["sessions"]))
            result = coaching.update(self.store, analysis(week["end"]), week["end"], GOAL, apply=True)
        third = self.store.active_coach()["weeks"][-1]
        q = next(s for s in third["sessions"] if s["prescription"]["kind"] == "tempo")
        self.assertEqual(q["prescription"]["progression_level"], 1)
        self.assertEqual([s["duration_minutes"] for s in q["prescription"]["steps"] if s["label"] == "effort"], [10,10,10])
        self.assertEqual(self.store.active_coach()["weeks"][0]["sessions"], original[0])
        self.assertEqual(self.store.active_coach()["weeks"][1]["sessions"], original[1])

    def test_training_limiter_is_not_automatically_a_current_symptom(self):
        day = self.session["prescription"]["date"]
        self.store.put_many("activity", [ride("one", day)])
        fb = successful(day)
        fb["limiter"] = "fatigue"
        coaching.record(self.store, self.session["id"], fb["recovery_date"], activity_id="one", feedback=fb)
        current = coaching.subjective_context(self.store, fb["recovery_date"])
        self.assertEqual(current["status"], "reported_recovered")
        coaching.checkin(self.store, fb["recovery_date"], "recovered", limiter="illness")
        self.assertEqual(coaching.subjective_context(self.store, fb["recovery_date"])["status"], "caution")

    def test_same_day_duplicate_updates_do_not_create_revisions(self):
        day = self.session["prescription"]["date"]
        self.store.put_many("activity", [ride("one", day)])
        args = dict(session_id=self.session["id"], as_of=day, activity_id="one", feedback={"rpe": 6})
        first = coaching.record(self.store, **args)
        second = coaching.record(self.store, **args)
        self.assertEqual(first["revision"], second["revision"])


class ProgressionTests(unittest.TestCase):
    def test_two_tolerated_exposures_progress_only_work_duration(self):
        rows = [report("2040-05-02", "s1"), report("2040-05-09", "s2")]
        decision = coaching.progression(rows, "2040-05-10", 200)
        self.assertEqual(decision["decision"], "progress")
        self.assertEqual(decision["target"]["progression_level"], 1)
        p = recommend(analysis("2040-05-10"), goal=GOAL, protocol="sweet_spot",
                      coaching={"target": decision["target"], "decision": decision["decision"], "reason": decision["reason"]})
        quality = next(w for w in p["week_plan"] if w["kind"] == "tempo")
        self.assertEqual([s["duration_minutes"] for s in quality["steps"] if s["label"] == "effort"], [10, 10])
        self.assertEqual([s["duration_minutes"] for s in quality["steps"] if s["label"] == "recovery"], [4])
        self.assertTrue(all(s["power_w"] == [176,184] for s in quality["steps"] if s["label"] == "effort"))
        self.assertIn("2×10", p["protocol"]["description"])
        self.assertEqual(p["quality_assessment"]["progression_level"], 1)

    def test_missing_feedback_never_failure_or_progress(self):
        r = report("2040-05-02")
        r["feedback"] = {}
        out = coaching.progression([r], "2040-05-03", 200)
        self.assertEqual(out["decision"], "repeat")
        self.assertIn("rpe", out["questions"])

    def test_non_capacity_interruption_repeats(self):
        r = report("2040-05-02")
        r["feedback"].update(limiter="equipment", work_completed="partial", difficulty="too_hard")
        self.assertEqual(coaching.progression([r], "2040-05-03", 200)["decision"], "repeat")

    def test_fatigue_reduces_level_and_not_recovered_holds(self):
        r = report("2040-05-02", level=1)
        r["feedback"]["difficulty"] = "too_hard"
        out = coaching.progression([r], "2040-05-03", 200)
        self.assertEqual(out["decision"], "regress")
        self.assertEqual(out["target"]["progression_level"], 0)
        r["feedback"]["recovery"] = "not_recovered"
        self.assertEqual(coaching.progression([r], "2040-05-03", 200)["decision"], "hold")

    def test_ftp_change_not_progress_and_measured_mismatch_not_pass(self):
        rows = [report("2040-05-02", "s1"), report("2040-05-09", "s2")]
        self.assertEqual(coaching.progression(rows, "2040-05-10", 220)["decision"], "hold")
        rows[-1]["interval_execution"]["status"] = "off_target"
        self.assertEqual(coaching.progression(rows, "2040-05-10", 200)["decision"], "repeat")

    def test_endurance_fatigue_also_informs_quality_decision(self):
        r = report("2040-05-02")
        r["kind"] = "endurance"
        r["feedback"] = {"limiter":"fatigue"}
        out = coaching.progression([r], "2040-05-03", 200)
        self.assertEqual(out["decision"], "hold")
        out = coaching.progression([r], "2040-05-04", 200, {"date":"2040-05-04","status":"reported_recovered"})
        self.assertEqual(out["decision"], "initial")

    def test_dated_recovery_does_not_reapply_past_endurance_fatigue(self):
        r = report("2040-05-02")
        r["kind"] = "endurance"
        r["feedback"]["limiter"] = "fatigue"
        out = coaching.progression([r], "2040-05-04", 200)
        self.assertEqual(out["decision"], "initial")

    def test_measured_and_reported_completion_conflict_does_not_progress(self):
        rows = [report("2040-05-02", "s1"), report("2040-05-09", "s2")]
        rows[-1]["interval_execution"]["status"] = "on_target"
        rows[-1]["feedback"]["work_completed"] = "partial"
        self.assertEqual(coaching.progression(rows, "2040-05-10", 200)["decision"], "repeat")

    def test_current_symptoms_win_over_progression(self):
        a = analysis()
        a["subjective_recovery"] = {"date": DAY, "status":"caution", "reports":[{"limiter":"illness"}]}
        p = recommend(a, goal=GOAL, protocol="sweet_spot",
                      coaching={"target": {"protocol": "sweet_spot", "dose": "entry", "progression_level": 1}})
        self.assertEqual(p["quality_work_minutes"], 0)


class CheckinTests(unittest.TestCase):
    def test_subjective_recovery_supports_history_based_dose_without_fabricating_wellness(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        coaching.checkin(store, DAY, "recovered")
        a = analysis()
        a["dimensions"] = {}
        a["subjective_recovery"] = coaching.subjective_context(store, DAY)
        p = recommend(a, goal=GOAL, protocol="sweet_spot")
        self.assertEqual(p["quality_work_minutes"], 24)
        self.assertEqual(store.records("wellness"), [])
        self.assertIsNone(coaching.subjective_context(store, "2040-05-02"))
        coaching.checkin(store, DAY, "not_recovered", limiter="fatigue")
        a["subjective_recovery"] = coaching.subjective_context(store, DAY)
        self.assertEqual(recommend(a, goal=GOAL)["quality_work_minutes"], 0)

    def test_explicit_current_recovery_resolves_prior_concern_without_automatic_progress(self):
        r = report("2040-05-02")
        r["feedback"]["recovery"] = "not_recovered"
        out = coaching.progression([r], "2040-05-05", 200, {"date":"2040-05-05","status":"reported_recovered"})
        self.assertEqual(out["decision"], "repeat")

    def test_old_successes_not_reused_after_regression(self):
        rows = [report("2040-05-02", "s1"),report("2040-05-09", "s2"),
                report("2040-05-16", "s3", level=1), report("2040-05-23", "s4")]
        self.assertEqual(coaching.progression(rows, "2040-05-24", 200)["decision"], "repeat")

    def test_two_rides_same_day_do_not_earn_progression(self):
        rows = [report("2040-05-02", "s1"), report("2040-05-02", "s2")]
        self.assertEqual(coaching.progression(rows, "2040-05-03", 200)["decision"], "repeat")


class ExecutionTests(unittest.TestCase):
    def test_native_alignment_and_missing_gaps(self):
        r = report("2040-05-02")
        session = {"prescription": r["prescription"], "feedback": {"workout_start_s": 0}}
        values = []
        for step in session["prescription"]["steps"]:
            values += [sum(step["power_w"])/2]*(step["duration_minutes"]*60)
        values += [values[-1]]
        stream = {"sampling": "native", "streams": {"time": list(range(len(values))), "watts": values}}
        out = coaching.interval_execution(session, ride("one", "2040-05-02"), stream)
        self.assertEqual(out["status"], "on_target")
        self.assertEqual(len(out["blocks"]), 2)
        session["feedback"] = {}
        self.assertEqual(coaching.interval_execution(session, {}, stream)["status"], "ungraded")
        session["feedback"]["workout_start_s"] = 0
        stream["streams"]["time"] = [0,3600]
        stream["streams"]["watts"] = [180,180]
        self.assertEqual(coaching.interval_execution(session, {}, stream)["status"], "ungraded")


class ServiceCoachingTests(unittest.TestCase):
    def test_real_service_cycle_and_goal_inputs_unchanged(self):
        svc = Service(":memory:")
        self.addCleanup(svc.store.close)
        anchor = date.fromisoformat(DAY)
        svc.call("set_goal", {"goal": GOAL})
        for i in (2,5,9,12):
            svc.call("import_activities", {"records": [ride(str(i), (anchor-timedelta(days=i)).isoformat(), 90, 168 if i in (5,12) else 130)]})
        svc.call("import_wellness", {"records": [{"date": (anchor-timedelta(days=i)).isoformat(), "resting_hr_bpm": 48, "device":"synthetic-band"} for i in range(8)]})
        goals = svc.call("get_goal", {})
        proposal = svc.call("propose_plan", {"as_of": DAY, "ftp": 200})
        started = svc.call("start_coaching", {"proposal_id": proposal["id"], "as_of": DAY})
        self.assertEqual(started["status"], "active")
        self.assertEqual(svc.call("propose_plan", {"as_of": DAY, "ftp": 200})["status"], "active_coaching")
        review = svc.call("coach_review", {"as_of": DAY, "ftp": 200})
        self.assertEqual(review["progression"]["decision"], "initial")
        human = svc.call("coach_review", {"as_of": DAY, "ftp": 200, "detail": "human"})["text"]
        self.assertIn("下一节", human)
        next_session = review["next_session"]
        day = next_session["date"]
        svc.call("import_activities", {"records": [ride("performed", day, next_session["prescription"]["duration_minutes"])]})
        svc.call("record_training", {"session_id": next_session["session_id"], "as_of": day, "activity_id": "performed", "feedback": {"rpe": 6}})
        review = svc.call("coach_review", {"as_of": day, "ftp": 200})
        self.assertTrue(any(q.get("field") == "recovery" for q in review["questions"]))
        svc.call("update_coaching", {"as_of": day, "ftp": 200, "apply": True})
        self.assertEqual(svc.call("get_goal", {}), goals)
