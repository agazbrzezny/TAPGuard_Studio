"""Streamlit AppTest integration of the real Guided Demo and Studio callbacks.

This checks live widget/session reruns. It is not a browser layout screenshot test.
"""
from __future__ import annotations

import io
import json
import sys
import time
import unittest
from pathlib import Path
from zipfile import ZipFile

from streamlit.testing.v1 import AppTest

DEMO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEMO_ROOT))


class GuidedDemoAppTests(unittest.TestCase):
    def make_app(self):
        app = AppTest.from_file(str(DEMO_ROOT / "app.py"), default_timeout=15).run()
        self.assert_clean(app)
        return app

    def assert_clean(self, app):
        self.assertEqual([error.message for error in app.exception], [])
        if "guided_session" in app.session_state:
            self.assertIsNone(app.session_state["guided_session"].get("error"))

    def wait_jobs(self, app):
        deadline = time.monotonic() + 15
        while ("gd_job" in app.session_state or "studio_job" in app.session_state) and time.monotonic() < deadline:
            time.sleep(0.03)
            app.run()
            self.assertEqual([error.message for error in app.exception], [])
        self.assertNotIn("gd_job", app.session_state)
        self.assertNotIn("studio_job", app.session_state)
        self.assert_clean(app)

    def click(self, app, key):
        self.assertFalse(app.button(key=key).disabled, key)
        app.button(key=key).click().run()
        self.wait_jobs(app)
        self.assert_clean(app)

    def guided(self, app, tour="hermes"):
        app.radio(key="workspace_mode").set_value("Guided Demo").run()
        self.assert_clean(app)
        if tour != app.session_state["guided_session"]["tour_id"]:
            app.selectbox(key="gd_tour_id").select(tour).run()
            self.assert_clean(app)
        self.assertEqual(app.session_state["guided_session"]["tour_id"], tour)

    def next(self, app):
        self.click(app, "gd_next_step")

    def verify(self, app):
        self.next(app)
        self.assertEqual(app.session_state["guided_session"]["step_id"], "verification")
        self.assertTrue(app.button(key="gd_next_step").disabled)
        self.click(app, "gd_action_verify")
        self.assertEqual(app.session_state["guided_session"]["step_id"], "verification")
        self.next(app)

    def replay(self, app):
        session = app.session_state["guided_session"]
        self.assertEqual(session["step_id"], "counterexample")
        self.assertTrue(app.button(key="gd_next_step").disabled)
        self.click(app, "gd_next_event")
        self.assertEqual(app.session_state["guided_session"]["step_id"], "counterexample")
        app.slider(key="gd_trace_index").set_value(len(session["trace"])).run()
        self.assert_clean(app)
        self.assertTrue(app.session_state["guided_session"]["trace_seen"])
        self.next(app)

    def prepare_evidence(self, app):
        self.assertEqual(app.session_state["guided_session"]["step_id"], "evidence")
        self.assertTrue(app.button(key="gd_next_step").disabled)
        self.click(app, "gd_action_evidence")
        session = app.session_state["guided_session"]
        self.assertIsNotNone(session["evidence_bytes"])
        with ZipFile(io.BytesIO(session["evidence_bytes"])) as archive:
            self.assertTrue(archive.namelist())
            self.assertTrue(any(name.endswith(".json") for name in archive.namelist()))
        self.assertEqual(len(app.get("download_button")), 3)
        self.assertFalse(any("What this run established" in item.value for item in app.markdown))
        self.next(app)
        self.assertTrue(app.session_state["guided_session"]["finished"])
        self.assertTrue(any("What this run established" in item.value for item in app.markdown))

    def finish_hermes(self, app):
        self.guided(app)
        self.verify(app)
        self.replay(app)
        self.click(app, "gd_action_coalition")
        self.next(app)
        self.click(app, "gd_action_repairs")
        self.next(app)
        self.click(app, "gd_action_recheck")
        self.next(app)
        self.prepare_evidence(app)

    def test_hermes_complete_tour_exit_restores_studio(self):
        app = self.make_app()
        app.selectbox(key="example_choice").select("Safe purchase").run()
        self.click(app, "load_example")
        self.click(app, "sidebar_verify")
        app.toggle(key="presentation_mode").set_value(True).run()
        original_source = app.session_state["scenario_text"]
        original_hash = app.session_state["run"]["model_hash"]
        original_label = app.session_state["source_label"]
        self.finish_hermes(app)
        self.assertFalse(app.toggle(key="gd_presentation_mode").value)
        session = app.session_state["guided_session"]
        self.assertEqual(session["baseline_run"]["result"].violation.kind, "untrusted_provenance")
        self.assertTrue(session["game_result"]["forceable"])
        self.assertTrue(session["candidate_run"]["completion_verified"])
        self.assertTrue(any("session-B can force" in item.value for item in app.markdown))
        self.assertTrue(any("Repaired-model forceability was not checked" in item.value for item in app.caption))
        self.click(app, "gd_exit")
        self.assertEqual(app.session_state["workspace_mode"], "Studio")
        self.assertEqual(app.session_state["scenario_text"], original_source)
        self.assertEqual(app.session_state["run"]["model_hash"], original_hash)
        self.assertEqual(app.session_state["source_label"], original_label)
        self.assertTrue(app.toggle(key="presentation_mode").value)

    def test_e7b_complete_tour_and_restart(self):
        app = self.make_app()
        self.guided(app, "e7b")
        self.verify(app)
        self.assertEqual(app.session_state["guided_session"]["step_id"], "schedule")
        self.click(app, "gd_action_schedule")
        self.assertTrue(app.button(key="gd_next_step").disabled)
        self.click(app, "gd_action_monitor")
        self.next(app)
        self.replay(app)
        self.click(app, "gd_action_guided")
        self.next(app)
        self.click(app, "gd_action_recheck")
        self.assertTrue(app.button(key="gd_next_step").disabled)
        self.click(app, "gd_action_compare")
        self.next(app)
        self.prepare_evidence(app)
        finished = app.session_state["guided_session"]
        monitor = finished["comparison"]["monitor"]
        answer = f"Original refusal: {100 * monitor['before']['abort_probability']:.2f}%. Repaired refusal: {100 * monitor['after']['abort_probability']:.2f}%."
        self.assertTrue(any(answer in item.value for item in app.markdown))
        self.assertTrue(any("Forceability: not checked" in item.value for item in app.caption))
        accepted_evidence = finished["evidence_bytes"]
        choices = finished["candidate_run"]["edges"]
        self.assertGreater(len(choices), 1)
        app.selectbox(key="gd_experiment_edge").select(choices[0]).run()
        self.click(app, "gd_experiment_verify")
        self.assertIsNotNone(app.session_state["gd_experiment"]["run"])
        self.assertEqual(len(app.get("download_button")), 5)
        app.selectbox(key="gd_experiment_edge").select(choices[1]).run()
        self.assert_clean(app)
        self.assertIsNone(app.session_state["gd_experiment"]["run"])
        self.assertIsNone(app.session_state["gd_experiment"].get("evidence_bytes"))
        self.assertEqual(len(app.get("download_button")), 3)
        self.assertEqual(app.session_state["guided_session"]["evidence_bytes"], accepted_evidence)
        old_hash = app.session_state["guided_session"]["baseline_run"]["model_hash"]
        self.click(app, "gd_restart")
        self.assertEqual(app.session_state["guided_session"]["tour_id"], "e7b")
        self.assertEqual(app.session_state["guided_session"]["step_id"], "workflow")
        self.assertIsNone(app.session_state["guided_session"]["baseline_run"])
        self.assertIsNone(app.session_state["guided_session"]["candidate_run"])
        app.selectbox(key="gd_tour_id").select("hermes").run()
        self.assert_clean(app)
        self.assertEqual(app.session_state["guided_session"]["tour_id"], "hermes")
        self.assertEqual(app.session_state["guided_session"]["step_id"], "workflow")
        self.assertNotIn(old_hash, json.dumps(app.session_state["guided_session"]["preview_cfg"]))

    def test_open_repaired_copy_enters_studio_without_stale_result(self):
        app = self.make_app()
        self.finish_hermes(app)
        repaired = app.session_state["guided_session"]["candidate_run"]["cfg"]
        self.click(app, "gd_open_model")
        self.assertEqual(app.session_state["workspace_mode"], "Studio")
        self.assertEqual(json.loads(app.session_state["scenario_text"]), repaired)
        self.assertEqual(app.session_state["analysis_mode"], "exhaustive")
        self.assertIn("repaired copy", app.session_state["source_label"])
        self.assertNotIn("run", app.session_state)
        self.click(app, "sidebar_verify")
        self.assertTrue(app.session_state["run"]["result"].safe_within_bound)

    def test_back_and_changed_repair_relock_downstream_widgets(self):
        app = self.make_app()
        self.finish_hermes(app)
        original_hash = app.session_state["guided_session"]["baseline_run"]["model_hash"]
        self.click(app, "gd_step_counterexample")
        self.click(app, "gd_previous_event")
        self.assertIsNotNone(app.session_state["guided_session"]["candidate_run"])
        self.click(app, "gd_step_repair")
        session = app.session_state["guided_session"]
        alternate = next(edge for edge in session["repairs"] if [edge] != session["selected_edges"])
        app.selectbox(key="gd_repair_choice").select(alternate).run()
        self.assert_clean(app)
        self.assertIsNone(app.session_state["guided_session"]["candidate_run"])
        self.assertIsNone(app.session_state["guided_session"]["evidence"])
        self.assertTrue(app.button(key="gd_step_evidence").disabled)
        self.assertEqual(app.session_state["guided_session"]["baseline_run"]["model_hash"], original_hash)

    def test_optional_experiment_rechecks_and_restore_keeps_evidence(self):
        app = self.make_app()
        self.finish_hermes(app)
        session = app.session_state["guided_session"]
        original_hash = session["baseline_run"]["model_hash"]
        repaired_hash = session["candidate_run"]["model_hash"]
        evidence = session["evidence_bytes"]
        edge = session["candidate_run"]["edges"][0]
        app.selectbox(key="gd_experiment_edge").select(edge).run()
        self.assert_clean(app)
        self.click(app, "gd_experiment_verify")
        variant = app.session_state["gd_experiment"]
        self.assertIsNotNone(variant["run"])
        self.assertEqual(len(app.get("download_button")), 5)
        original_trace_index = app.session_state["guided_session"]["trace_index"]
        original_step = app.session_state["guided_session"]["step_id"]
        self.assertEqual(variant["trace_index"], 0)
        self.click(app, "gd_experiment_next_event")
        self.assertEqual(app.session_state["gd_experiment"]["trace_index"], 1)
        app.slider(key="gd_experiment_trace_index").set_value(len(variant["trace"])).run()
        self.assert_clean(app)
        self.assertEqual(app.session_state["guided_session"]["trace_index"], original_trace_index)
        self.assertEqual(app.session_state["guided_session"]["step_id"], original_step)
        self.assertTrue(any("Why this step violates the policy" in item.value for item in app.markdown))
        with ZipFile(io.BytesIO(variant["evidence_bytes"])) as archive:
            report = json.loads(archive.read("report.json"))
            self.assertEqual(json.loads(archive.read("variant.json")), variant["run"]["cfg"])
            self.assertEqual(report["artifact_kind"], "experiment")
            self.assertTrue(report["experiment"]["completion_not_checked"])
            self.assertIsNone(report["repaired"])
            self.assertEqual(report["original"]["model_hash"], variant["run"]["model_hash"])
        self.assertTrue(app.session_state["guided_session"]["finished"])
        self.assertEqual(app.session_state["guided_session"]["baseline_run"]["model_hash"], original_hash)
        self.assertEqual(app.session_state["guided_session"]["candidate_run"]["model_hash"], repaired_hash)
        self.assertEqual(app.session_state["guided_session"]["evidence_bytes"], evidence)
        self.click(app, "gd_experiment_restore")
        self.assertNotIn("gd_experiment", app.session_state)
        self.assertEqual(app.session_state["guided_session"]["evidence_bytes"], evidence)
        self.assertEqual(app.selectbox(key="gd_experiment_edge").value, None)
        self.assertEqual(len(app.get("download_button")), 3)
        self.assertNotIn("gd_experiment_trace_index", app.session_state)

    def test_final_summary_opens_independent_evidence_checker(self):
        app = self.make_app()
        self.finish_hermes(app)
        accepted = app.session_state["guided_session"]["candidate_run"]["model_hash"]
        self.click(app, "gd_check_evidence")
        self.assertEqual(app.session_state["workspace_mode"], "Evidence checker")
        self.assertEqual(app.session_state["guided_session"]["candidate_run"]["model_hash"], accepted)


if __name__ == "__main__":
    unittest.main()
