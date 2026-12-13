"""Live-result gates and isolation for the two Guided Demo workflows."""
from __future__ import annotations

import copy
import io
import json
import sys
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import guided_demo as gd
from analysis_service import stamp_result
from jobs import poll_job


class GuidedDemoStateTests(unittest.TestCase):
    def setUp(self):
        self.normal_run = object()
        self.store = {"run": self.normal_run, "scenario_text": "normal studio input", "page": "Workbench"}
        self.fake_st = SimpleNamespace(session_state=self.store, spinner=lambda _: nullcontext())
        self.patched_st = patch.object(gd, "st", self.fake_st)
        self.patched_st.start()
        self.addCleanup(self.patched_st.stop)
        self.store[gd.SESSION_KEY] = gd.new_session("hermes")

    @property
    def session(self):
        return self.store[gd.SESSION_KEY]

    def finish_job(self):
        deadline = time.monotonic() + 15
        while self.store.get("gd_job") is not None and time.monotonic() < deadline:
            gd.poll_guided_job()
            if self.store.get("gd_job") is not None:
                time.sleep(0.01)
        if self.store.get("gd_job") is not None:
            gd.cancel_guided_job()
            self.fail("Guided worker did not terminate before the test deadline")

    def perform(self, action):
        gd._perform(action)
        self.finish_job()

    def verify(self):
        gd._navigate("verification")
        self.perform("verify")
        self.assertIsNone(self.session["error"])
        self.assertIsNotNone(self.session["baseline_run"])

    def hermes_repair(self):
        self.verify()
        gd._set_trace_index(len(self.session["trace"]))
        self.perform("coalition")
        self.perform("repairs")
        self.perform("recheck")
        self.assertIsNone(self.session["error"])
        self.assertTrue(gd.has_accepted_repair(self.session))

    def test_live_hermes_gates_and_export(self):
        self.assertFalse(gd.can_enter(self.session, "counterexample"))
        self.verify()
        self.assertEqual(self.session["step_id"], "verification")
        self.assertTrue(gd.can_enter(self.session, "counterexample"))
        self.assertFalse(gd.can_enter(self.session, "coalition"))
        gd._set_trace_index(len(self.session["trace"]))
        self.assertTrue(gd.can_enter(self.session, "coalition"))
        self.perform("coalition")
        self.assertTrue(gd.can_enter(self.session, "repair"))
        self.perform("repairs")
        self.assertIn(tuple(self.session["selected_edges"][0]), self.session["repairs"])
        self.assertFalse(gd.can_enter(self.session, "evidence"))
        self.perform("recheck")
        self.assertTrue(gd.can_enter(self.session, "evidence"))
        gd._navigate("evidence")
        self.assertFalse(gd.can_next(self.session))
        self.perform("evidence")
        self.assertIsNone(self.session["error"])
        self.assertTrue(gd.can_next(self.session))
        report = self.session["evidence"]
        self.assertEqual(report["original"]["model_hash"], self.session["baseline_run"]["model_hash"])
        self.assertEqual(report["repaired"]["model_hash"], self.session["candidate_run"]["model_hash"])
        with ZipFile(io.BytesIO(self.session["evidence_bytes"])) as archive:
            self.assertTrue(archive.namelist())
            self.assertTrue(any(name.endswith(".json") for name in archive.namelist()))
        gd._next()
        self.assertTrue(self.session["finished"])
        self.assertIs(self.store["run"], self.normal_run)
        self.assertEqual(self.store["scenario_text"], "normal studio input")

    def test_e7b_live_path_requires_tradeoff_comparison(self):
        gd._restart("e7b")
        self.verify()
        self.assertFalse(gd.can_enter(self.session, "counterexample"))
        self.perform("schedule")
        self.assertFalse(gd.can_enter(self.session, "counterexample"))
        self.perform("monitor")
        self.assertTrue(gd.can_enter(self.session, "counterexample"))
        gd._set_trace_index(len(self.session["trace"]))
        self.perform("guided")
        self.assertIsNone(self.session["error"])
        self.assertTrue(self.session["guided_result"]["verified_safe_and_goal_preserving"])
        self.assertFalse(gd.can_enter(self.session, "evidence"))
        self.perform("recheck")
        self.assertTrue(gd.has_accepted_repair(self.session))
        self.assertFalse(gd.can_enter(self.session, "evidence"))
        self.perform("compare")
        self.assertTrue(gd.can_enter(self.session, "evidence"))
        self.perform("evidence")
        self.assertIsNone(self.session["error"])
        self.assertIsNotNone(self.session["evidence"]["comparison"])

    def test_back_and_replay_never_run_solver_or_discard_results(self):
        self.hermes_repair()
        baseline, candidate = self.session["baseline_run"], self.session["candidate_run"]
        with patch.object(gd, "start_job", side_effect=AssertionError("navigation started an analysis")):
            gd._navigate("counterexample")
            gd._set_trace_index(0)
            gd._navigate("verification")
            gd._navigate("workflow")
        self.assertIs(self.session["baseline_run"], baseline)
        self.assertIs(self.session["candidate_run"], candidate)
        self.assertTrue(self.session["trace_seen"])

    def test_new_selection_invalidates_only_repair_descendants(self):
        self.hermes_repair()
        self.perform("evidence")
        baseline = self.session["baseline_run"]
        alternate = next(edge for edge in self.session["repairs"] if list(self.session["selected_edges"]) != [edge])
        self.store["gd_repair_choice"] = alternate
        gd._select_repair()
        self.assertIs(self.session["baseline_run"], baseline)
        self.assertIsNone(self.session["candidate_run"])
        self.assertIsNone(self.session["comparison"])
        self.assertIsNone(self.session["evidence"])
        self.assertFalse(gd.can_enter(self.session, "evidence"))

    def test_stale_provenance_never_opens_gate(self):
        self.hermes_repair()
        self.session["candidate_run"]["base_model_hash"] = "other-model"
        self.assertFalse(gd.has_accepted_repair(self.session))
        self.assertFalse(gd.can_enter(self.session, "evidence"))
        self.session["game_result"]["input_hash"] = "other-input"
        self.assertFalse(gd.can_enter(self.session, "repair"))

    def test_restart_removes_only_guided_widgets_and_results(self):
        self.hermes_repair()
        self.store.update(gd_trace_index=4, gd_repair_choice=("bind_B", "bind_A"), gd_old_widget=True,
                          nominal=True, coalition=["normal actor"])
        with patch.object(gd, "start_job", side_effect=AssertionError("restart ran engine")):
            gd._restart("e7b")
        self.assertEqual(self.session["tour_id"], "e7b")
        self.assertEqual(self.session["step_id"], "workflow")
        self.assertIsNone(self.session["baseline_run"])
        self.assertEqual([key for key in self.store if key.startswith("gd_")], ["gd_tour_id"])
        self.assertTrue(self.store["nominal"])
        self.assertEqual(self.store["coalition"], ["normal actor"])
        self.assertIs(self.store["run"], self.normal_run)

    def test_failed_retry_cannot_reuse_old_verification(self):
        self.hermes_repair()
        with patch.object(gd, "start_job", side_effect=RuntimeError("test engine unavailable")):
            self.perform("verify")
        self.assertIn("test engine unavailable", self.session["error"])
        self.assertIsNone(self.session["baseline_run"])
        self.assertIsNone(self.session["candidate_run"])
        self.assertFalse(gd.can_enter(self.session, "counterexample"))

    def test_unexpected_empty_search_can_be_exported_but_not_completed(self):
        self.verify()
        gd._set_trace_index(len(self.session["trace"]))
        self.perform("coalition")
        gd._apply_job_result("repairs", stamp_result(self.session["baseline_run"], {"repairs": []}))
        self.assertTrue(gd.can_enter(self.session, "recheck"))
        self.assertTrue(gd.can_enter(self.session, "evidence"))
        gd._navigate("evidence")
        self.perform("evidence")
        self.assertIsNone(self.session["error"])
        self.assertFalse(gd.can_next(self.session))
        self.assertIsNone(self.session["evidence"]["repaired"])

    def test_real_worker_cancel_restart_and_late_result_are_rejected(self):
        source = self.session["source"]
        gd._navigate("verification")
        gd._perform("verify")
        old_job = self.store["gd_job"]["job"]
        old_session_id = self.session["session_id"]
        gd._restart("e7b")
        terminal = poll_job(old_job)
        self.assertEqual(terminal["state"], "cancelled")
        gd._consume_guided_terminal(terminal)
        self.assertNotEqual(self.session["session_id"], old_session_id)
        self.assertIsNone(self.session["baseline_run"])
        self.assertNotEqual(self.session["source"], source)
        self.assertNotIn("gd_job", self.store)
        self.assertIs(self.store["run"], self.normal_run)

    def test_navigation_cancels_real_worker_and_preserves_input(self):
        source = self.session["source"]
        gd._navigate("verification")
        gd._perform("verify")
        job = self.store["gd_job"]["job"]
        gd._navigate("workflow")
        self.assertEqual(poll_job(job)["state"], "cancelled")
        self.assertEqual(self.session["source"], source)
        self.assertIsNone(self.session["baseline_run"])
        self.assertNotIn("gd_job", self.store)

    def test_real_timeout_does_not_create_a_verdict(self):
        source = self.session["source"]
        self.store["analysis_timeout_s"] = 0.001
        self.perform("verify")
        self.assertEqual(self.store["gd_job_notice"]["state"], "timed_out")
        self.assertIsNone(self.session["baseline_run"])
        self.assertEqual(self.session["source"], source)
        self.assertIn("No new verdict", self.session["error"])

    def test_completed_but_uncommitted_old_job_cannot_enter_new_session(self):
        gd._navigate("verification")
        gd._perform("verify")
        job = self.store["gd_job"]["job"]
        deadline = time.monotonic() + 15
        snapshot = poll_job(job)
        while snapshot["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
            snapshot = poll_job(job)
        self.assertEqual(snapshot["state"], "completed")
        gd._restart("hermes")
        gd._consume_guided_terminal(snapshot)
        self.assertIsNone(self.session["baseline_run"])
        self.assertEqual(self.session["step_id"], "workflow")

    def test_experiment_and_restore_preserve_accepted_evidence(self):
        self.hermes_repair()
        self.perform("evidence")
        baseline, candidate = self.session["baseline_run"], self.session["candidate_run"]
        evidence = self.session["evidence_bytes"]
        self.store["gd_experiment_edge"] = candidate["edges"][0]
        gd._choose_experiment_edge()
        self.perform("experiment")
        variant = self.store["gd_experiment"]
        self.assertIsNotNone(variant["run"])
        self.assertIs(self.session["baseline_run"], baseline)
        self.assertIs(self.session["candidate_run"], candidate)
        self.assertEqual(self.session["evidence_bytes"], evidence)
        gd._restore_checked_repair()
        self.assertNotIn("gd_experiment", self.store)
        self.assertIs(self.session["candidate_run"], candidate)
        self.assertEqual(self.session["evidence_bytes"], evidence)

    def test_cancel_experiment_leaves_accepted_results_intact(self):
        self.hermes_repair()
        self.perform("evidence")
        candidate, evidence = self.session["candidate_run"], self.session["evidence_bytes"]
        self.store["gd_experiment_edge"] = candidate["edges"][0]
        gd._choose_experiment_edge()
        gd._perform("experiment")
        job = self.store["gd_job"]["job"]
        gd._restore_checked_repair()
        self.assertEqual(poll_job(job)["state"], "cancelled")
        self.assertNotIn("gd_experiment", self.store)
        self.assertIs(self.session["candidate_run"], candidate)
        self.assertEqual(self.session["evidence_bytes"], evidence)

    def test_changing_candidate_stops_recheck_and_keeps_baseline(self):
        self.hermes_repair()
        baseline = self.session["baseline_run"]
        alternate = next(edge for edge in self.session["repairs"]
                         if [edge] != self.session["selected_edges"])
        gd._perform("recheck")
        old_job = self.store["gd_job"]["job"]
        self.store["gd_repair_choice"] = alternate
        gd._select_repair()
        snapshot = poll_job(old_job)
        self.assertEqual(snapshot["state"], "cancelled")
        gd._consume_guided_terminal(snapshot)
        self.assertIs(self.session["baseline_run"], baseline)
        self.assertIsNone(self.session["candidate_run"])
        self.assertEqual(self.session["selected_edges"], [alternate])
        self.assertFalse(gd.can_enter(self.session, "evidence"))

    def test_experimental_replay_and_export_preserve_main_tour(self):
        self.hermes_repair()
        self.perform("evidence")
        baseline, candidate = self.session["baseline_run"], self.session["candidate_run"]
        evidence, position, step = self.session["evidence_bytes"], self.session["trace_index"], self.session["step_id"]
        self.store["gd_experiment_edge"] = candidate["edges"][0]
        gd._choose_experiment_edge()
        self.perform("experiment")
        variant = self.store["gd_experiment"]
        self.assertIs(gd._current_experiment_run(self.session, variant), variant["run"])
        self.assertIsNotNone(gd._current_experiment_bundle(self.session, variant))
        with patch.object(gd, "start_job", side_effect=AssertionError("Replay must not run an analysis")):
            gd._set_experiment_trace_index(1)
            gd._set_experiment_trace_index(len(variant["trace"]))
        self.assertEqual(variant["trace_index"], len(variant["trace"]))
        self.assertEqual(self.session["trace_index"], position)
        self.assertEqual(self.session["step_id"], step)
        self.assertIs(self.session["baseline_run"], baseline)
        self.assertIs(self.session["candidate_run"], candidate)
        self.assertEqual(self.session["evidence_bytes"], evidence)
        with ZipFile(io.BytesIO(variant["evidence_bytes"])) as archive:
            report = json.loads(archive.read("report.json"))
            self.assertEqual(json.loads(archive.read("variant.json")), variant["run"]["cfg"])
        self.assertTrue(report["experiment"]["completion_not_checked"])
        self.assertIsNone(report["repaired"])

    def test_experimental_retry_and_stale_context_remove_replay_and_downloads(self):
        self.hermes_repair()
        self.perform("evidence")
        self.store["gd_experiment_edge"] = self.session["candidate_run"]["edges"][0]
        gd._choose_experiment_edge()
        self.perform("experiment")
        variant = self.store["gd_experiment"]
        evidence = self.session["evidence_bytes"]
        original_context = copy.deepcopy(variant["result_context"])
        variant["result_context"]["experiment_id"] = "other-variant"
        self.assertIsNone(gd._current_experiment_run(self.session, variant))
        self.assertIsNone(gd._current_experiment_bundle(self.session, variant))
        variant["result_context"] = original_context
        variant["evidence"]["experiment"]["experiment_id"] = "0" * 32
        self.assertIsNone(gd._current_experiment_bundle(self.session, variant))
        gd._perform("experiment")
        self.assertIsNone(variant["run"])
        self.assertEqual(variant["trace"], [])
        self.assertIsNone(variant["evidence_bytes"])
        self.assertIsNone(gd._current_experiment_run(self.session, variant))
        gd.cancel_guided_job()
        self.assertEqual(self.session["evidence_bytes"], evidence)

    def test_finish_requires_current_accepted_evidence(self):
        self.hermes_repair()
        self.perform("evidence")
        self.assertTrue(gd.can_finish(self.session))
        self.session["evidence"]["repaired"]["model_hash"] = "other-model"
        self.assertFalse(gd.can_finish(self.session))


if __name__ == "__main__":
    unittest.main()
