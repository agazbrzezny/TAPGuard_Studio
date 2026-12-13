"""Regression tests through actual Streamlit widgets and the R7 engine."""
from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

DEMO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEMO_ROOT))


class StudioAppTests(unittest.TestCase):
    @staticmethod
    def expensive_model():
        return json.dumps({"approval_ttl": 30, "actions": [
            {"name": f"wait_{index}", "actor": "worker", "kind": "wait", "delay": 1}
            for index in range(24)
        ]})

    def make_app(self):
        app = AppTest.from_file(str(DEMO_ROOT / "app.py"), default_timeout=20).run()
        self.assert_clean(app)
        return app

    def assert_clean(self, app):
        self.assertEqual([item.message for item in app.exception], [])

    def click(self, app, key):
        self.assertFalse(app.button(key=key).disabled)
        app.button(key=key).click().run()
        self.settle(app)
        self.assert_clean(app)

    def settle(self, app):
        deadline = time.monotonic() + 20
        while any(key in app.session_state for key in ("studio_job", "gd_job", "ec_job")):
            self.assertLess(time.monotonic(), deadline, "Workspace worker did not settle")
            time.sleep(0.04)
            app.run()
            self.assert_clean(app)

    def page(self, app, name):
        app.radio(key="page").set_value(name).run()
        self.assert_clean(app)

    def verify(self, app):
        self.click(app, "sidebar_verify")
        self.assertIn("run", app.session_state)

    def test_analysis_modes_match_the_executed_check_and_export_scope(self):
        app = self.make_app()
        app.radio(key="analysis_mode").set_value("nominal").run()
        self.assertEqual(app.button(key="welcome_verify").label, "Check listed order")
        self.click(app, "welcome_verify")
        self.assertTrue(app.session_state["run"]["result"].safe_within_bound)
        self.assertTrue(app.session_state["run"]["nominal"])
        self.page(app, "Evidence")
        report = json.loads(app.json[0].value)
        self.assertFalse(report["original"]["analysis"]["full_finite_model_check"])

        app.radio(key="analysis_mode").set_value("bounded").run()
        self.assertNotIn("run", app.session_state)
        app.slider(key="bound").set_value(2).run()
        self.assertEqual(app.button(key="welcome_verify").label, "Check bounded interleavings")
        self.click(app, "welcome_verify")
        self.assertEqual(app.session_state["run"]["bound"], 2)
        self.assertTrue(app.session_state["run"]["result"].safe_within_bound)

        app.radio(key="analysis_mode").set_value("exhaustive").run()
        self.assertEqual(app.button(key="welcome_verify").label, "Verify all interleavings")
        self.click(app, "welcome_verify")
        self.assertEqual(app.session_state["run"]["bound"], 4)
        self.assertEqual(app.session_state["run"]["result"].violation.kind, "untrusted_provenance")
        self.assertFalse(app.session_state["run"]["nominal"])

    def test_coalition_controls_survive_navigation_and_idle_change_invalidates_both_results(self):
        app = self.make_app()
        self.verify(app)
        self.page(app, "Adversaries")
        app.multiselect(key="coalition").set_value(["session-B"]).run()
        app.selectbox(key="idle").set_value("resume").run()
        self.click(app, "analyse_coalition")
        self.click(app, "find_minimal")
        self.assertEqual(app.session_state["game_result"]["idle"], "resume")
        self.assertEqual(app.session_state["minimal_result"]["idle"], "resume")
        self.page(app, "Workbench")
        self.page(app, "Adversaries")
        self.assertEqual(app.selectbox(key="idle").value, "resume")
        self.assertEqual(app.multiselect(key="coalition").value, ["session-B"])
        self.assertEqual(app.session_state["game_result"]["coalition"], ["session-B"])

        app.selectbox(key="idle").set_value("halt").run()
        self.assertNotIn("game_result", app.session_state)
        self.assertNotIn("minimal_result", app.session_state)
        self.click(app, "analyse_coalition")
        self.click(app, "find_minimal")
        self.page(app, "Evidence")
        report = json.loads(app.json[0].value)
        self.assertEqual(report["game"]["idle"], "halt")
        self.assertEqual(report["minimal_coalitions"]["idle"], "halt")

    def test_repair_methods_navigation_and_changed_candidate_never_reuse_wrong_recheck(self):
        app = self.make_app()
        self.verify(app)
        self.page(app, "Repair")
        self.click(app, "find_one_edge")
        alternate = tuple(app.session_state["repairs"][1])
        app.selectbox(key="repair_choice").set_value(alternate).run()
        self.click(app, "recheck_single")
        self.assertEqual(app.session_state["after_result"]["edges"], [alternate])
        self.page(app, "Workbench")
        self.page(app, "Repair")
        self.assertEqual(app.selectbox(key="repair_choice").value, alternate)
        self.assertIn("calculate_comparison", [button.key for button in app.button])

        first = tuple(app.session_state["repairs"][0])
        app.selectbox(key="repair_choice").set_value(first).run()
        self.assertNotIn("after_result", app.session_state)
        self.click(app, "recheck_single")
        app.radio(key="repair_mode").set_value("guided").run()
        self.assertNotIn("after_result", app.session_state)
        self.click(app, "guided_run")
        self.click(app, "recheck_guided")
        self.assertEqual(app.session_state["after_result"]["method"], "guided")
        self.page(app, "Workbench")
        self.page(app, "Repair")
        self.assertEqual(app.radio(key="repair_mode").value, "guided")
        app.radio(key="repair_mode").set_value("single-edge").run()
        self.assert_clean(app)
        self.assertNotIn("after_result", app.session_state)
        self.assertNotIn("comparison_result", app.session_state)

    def test_render_and_export_do_not_repeat_expensive_repair_analyses(self):
        app = self.make_app()
        self.verify(app)
        self.page(app, "Repair")
        app.radio(key="repair_mode").set_value("guided").run()
        self.click(app, "guided_run")
        self.click(app, "recheck_guided")
        self.click(app, "calculate_comparison")
        repaired_hash = app.session_state["after_result"]["model_hash"]
        with patch("jobs.start_job", side_effect=AssertionError("Unexpected analysis job")) as job, \
             patch("analysis_service.verify", side_effect=AssertionError("Unexpected verifier call")) as verifier, \
             patch("analysis_service.random_monitor_probability", side_effect=AssertionError("Unexpected monitor call")) as monitor, \
             patch("analysis_service.bsp_run", side_effect=AssertionError("Unexpected schedule call")) as scheduler, \
             patch("experimental_extensions.guided_repair", side_effect=AssertionError("Unexpected guided search")) as search:
            app.run()
            self.assert_clean(app)
            self.page(app, "Evidence")
            self.assertFalse(list(app.error))
            report = json.loads(app.json[0].value)
            self.assertEqual(report["repaired"]["model_hash"], repaired_hash)
            self.assertTrue(report["repaired"]["analysis"]["full_finite_model_check"])
            self.assertTrue(report["repair"]["completion_verified"])
            self.assertIsNotNone(report["comparison"]["monitor"])
            self.assertEqual(len(app.get("download_button")), 3)
            self.page(app, "Repair")
            for operation in (job, verifier, monitor, scheduler, search):
                operation.assert_not_called()

    def test_edit_invalid_model_and_load_example_have_accurate_identity_and_no_stale_run(self):
        app = self.make_app()
        self.verify(app)
        source = app.session_state["scenario_text"]
        original_hash = app.session_state["run"]["model_hash"]
        app.selectbox(key="example_choice").set_value("Safe purchase").run()
        self.assertEqual(app.session_state["scenario_text"], source)
        self.assertEqual(app.session_state["run"]["model_hash"], original_hash)
        self.assertEqual(app.session_state["source_label"], "Hermes · shared route (unsafe)")
        edited = json.loads(source)
        edited["approval_ttl"] = 31
        app.text_area(key="scenario_text").set_value(json.dumps(edited)).run()
        self.assertEqual(app.session_state["source_label"], "Edited JSON model")
        self.assertNotIn("run", app.session_state)
        self.verify(app)
        self.assertNotEqual(app.session_state["run"]["model_hash"], original_hash)

        app.text_area(key="scenario_text").set_value("{invalid json").run()
        self.click(app, "sidebar_verify")
        self.assertNotIn("run", app.session_state)
        self.assertIn("could not be completed", app.session_state["error"])
        self.click(app, "load_example")
        self.assertNotIn("error", app.session_state)
        self.assertEqual(app.session_state["source_label"], "Safe purchase")
        self.verify(app)
        self.assertTrue(app.session_state["run"]["result"].safe_within_bound)

    def test_trace_progress_survives_navigation_and_opening_repair_creates_new_model(self):
        app = self.make_app()
        self.verify(app)
        original_hash = app.session_state["run"]["model_hash"]
        self.page(app, "Witness")
        self.click(app, "trace_next")
        app.slider(key="replay_step").set_value(4).run()
        self.assertTrue(any("untrusted_provenance" in error.value for error in app.error))
        self.page(app, "Workbench")
        self.page(app, "Witness")
        self.assertEqual(app.slider(key="replay_step").value, 4)
        self.page(app, "Repair")
        self.click(app, "find_one_edge")
        self.click(app, "recheck_single")
        repaired_cfg = app.session_state["after_result"]["cfg"]
        self.click(app, "open_repaired")
        self.assertEqual(json.loads(app.session_state["scenario_text"]), repaired_cfg)
        self.assertEqual(app.session_state["source_label"], "Repaired model · new working copy")
        self.assertNotIn("run", app.session_state)
        self.assertNotIn("after_result", app.session_state)
        self.verify(app)
        self.assertNotEqual(app.session_state["run"]["model_hash"], original_hash)
        self.assertTrue(app.session_state["run"]["result"].safe_within_bound)

    def test_cancel_stops_job_preserves_model_and_a_new_input_rejects_the_old_result(self):
        from adapter import read_preset
        from jobs import poll_job
        app = self.make_app()
        source = self.expensive_model()
        app.text_area(key="scenario_text").set_value(source).run()
        app.button(key="sidebar_verify").click().run()
        job = app.session_state["studio_job"]
        self.click(app, f"job_cancel_{job.job_id}")
        self.assertEqual(poll_job(job)["state"], "cancelled")
        self.assertNotIn("run", app.session_state)
        self.assertEqual(app.session_state["scenario_text"], source)
        self.assertIn("no verdict", app.session_state["analysis_notice"])

        app.button(key="sidebar_verify").click().run()
        old_job = app.session_state["studio_job"]
        new_source = read_preset("Safe purchase")
        app.text_area(key="scenario_text").set_value(new_source).run()
        self.assertEqual(poll_job(old_job)["state"], "cancelled")
        self.assertNotIn("studio_job", app.session_state)
        self.assertNotIn("run", app.session_state)
        self.verify(app)
        self.assertTrue(app.session_state["run"]["result"].safe_within_bound)
        self.assertEqual(json.loads(new_source), app.session_state["run"]["cfg"])

    def test_timeout_is_not_a_safety_verdict_and_workspace_change_cancels_pending_work(self):
        from jobs import poll_job
        app = self.make_app()
        source = self.expensive_model()
        app.text_area(key="scenario_text").set_value(source).run()
        app.number_input(key="analysis_timeout_s").set_value(1).run()
        self.click(app, "sidebar_verify")
        self.assertNotIn("run", app.session_state)
        self.assertIn("Time limit reached", app.session_state["analysis_notice"])
        self.assertEqual(app.session_state["scenario_text"], source)
        app.number_input(key="analysis_timeout_s").set_value(30).run()
        app.button(key="sidebar_verify").click().run()
        job = app.session_state["studio_job"]
        app.radio(key="workspace_mode").set_value("Guided Demo").run()
        self.assert_clean(app)
        self.assertEqual(poll_job(job)["state"], "cancelled")
        self.assertNotIn("studio_job", app.session_state)
        app.radio(key="workspace_mode").set_value("Studio").run()
        self.assert_clean(app)
        self.assertEqual(app.session_state["scenario_text"], source)
        self.assertNotIn("run", app.session_state)

    def test_three_workspaces_preserve_studio_and_guided_results_independently(self):
        app = self.make_app()
        app.selectbox(key="example_choice").select("Safe purchase").run()
        self.click(app, "load_example")
        self.verify(app)
        original_source = app.session_state["scenario_text"]
        original_hash = app.session_state["run"]["model_hash"]
        self.page(app, "Evidence")
        self.click(app, "open_evidence_checker")
        self.assertEqual(app.session_state["workspace_mode"], "Evidence checker")
        self.assertTrue(any("Check an evidence bundle" in item.value for item in app.subheader))

        app.radio(key="workspace_mode").set_value("Guided Demo").run()
        self.assert_clean(app)
        self.click(app, "gd_next_step")
        self.click(app, "gd_action_verify")
        guided_hash = app.session_state["guided_session"]["baseline_run"]["model_hash"]
        self.assertNotEqual(guided_hash, original_hash)
        app.radio(key="workspace_mode").set_value("Evidence checker").run()
        self.assert_clean(app)
        app.radio(key="workspace_mode").set_value("Guided Demo").run()
        self.assert_clean(app)
        self.assertEqual(app.session_state["guided_session"]["baseline_run"]["model_hash"], guided_hash)
        self.assertEqual(app.session_state["guided_session"]["step_id"], "verification")

        app.radio(key="workspace_mode").set_value("Studio").run()
        self.assert_clean(app)
        self.assertEqual(app.session_state["scenario_text"], original_source)
        self.assertEqual(app.session_state["run"]["model_hash"], original_hash)
        self.assertEqual(app.session_state["page"], "Evidence")
        self.assertEqual(app.session_state["source_label"], "Safe purchase")

    def test_opening_checker_without_a_result_cancels_work_and_preserves_input(self):
        from jobs import poll_job
        app = self.make_app()
        app.radio(key="workspace_mode").set_value("Evidence checker").run()
        self.assert_clean(app)
        self.assertNotIn("run", app.session_state)
        app.radio(key="workspace_mode").set_value("Studio").run()
        self.assert_clean(app)
        source = self.expensive_model()
        app.text_area(key="scenario_text").set_value(source).run()
        app.button(key="sidebar_verify").click().run()
        job = app.session_state["studio_job"]
        app.radio(key="workspace_mode").set_value("Evidence checker").run()
        self.assert_clean(app)
        self.assertEqual(poll_job(job)["state"], "cancelled")
        app.radio(key="workspace_mode").set_value("Studio").run()
        self.assert_clean(app)
        self.assertEqual(app.session_state["scenario_text"], source)
        self.assertNotIn("run", app.session_state)


if __name__ == "__main__":
    unittest.main()
