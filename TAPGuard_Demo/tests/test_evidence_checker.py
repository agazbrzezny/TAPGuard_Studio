"""Independent checker input, real reproduction jobs and Streamlit lifecycle."""
from __future__ import annotations

import copy
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

DEMO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEMO_ROOT))

import evidence_checker as ec
from adapter import read_preset
from analysis_service import make_run, recheck_repair
from evidence import build_evidence, evidence_zip
from experiment import accept_variant_result, make_variant
from experiment_evidence import build_experiment_evidence
from jobs import poll_job, wait_job


def encoded(report):
    return json.dumps(report, ensure_ascii=True).encode("utf-8")


def checked_experiment():
    original = make_run(read_preset("Hermes · shared route (unsafe)"))
    after = recheck_repair(original, [("bind_B", "bind_A")])
    variant = make_variant(original, after, ("bind_B", "bind_A"))
    accept_variant_result(variant, make_run(variant["source"]))
    return build_experiment_evidence(original, after, variant)


class EvidenceCheckerStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hermes = build_evidence(make_run(read_preset("Hermes · shared route (unsafe)")))
        cls.safe = build_evidence(make_run(read_preset("Safe purchase")))

    def setUp(self):
        self.studio = object()
        self.guided = {"unchanged": object()}
        self.store = {"run": self.studio, "scenario_text": "untouched Studio model",
                      "guided_session": self.guided, "analysis_timeout_s": 10}
        self.patcher = patch.object(ec, "st", SimpleNamespace(session_state=self.store))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(ec.cancel_evidence_job)

    def complete(self):
        deadline = time.monotonic() + 15
        while self.store.get("ec_job") is not None and time.monotonic() < deadline:
            ec.collect_evidence_job()
            if self.store.get("ec_job") is not None:
                time.sleep(0.015)
        self.assertNotIn("ec_job", self.store)
        return self.store["ec_result"]

    def assert_independent(self):
        self.assertIs(self.store["run"], self.studio)
        self.assertIs(self.store["guided_session"], self.guided)
        self.assertEqual(self.store["scenario_text"], "untouched Studio model")
        self.assertTrue(all(key.startswith("ec_") for key in self.store
                            if key not in {"run", "scenario_text", "guided_session", "analysis_timeout_s"}))

    def test_standard_zip_reproduces_real_results_and_preserves_other_workspaces(self):
        self.assertTrue(ec.set_evidence_input(evidence_zip(self.hermes), "hermes.zip"))
        preview = ec.evidence_preview(self.store["ec_report"])
        self.assertFalse(preview["experimental"])
        self.assertEqual(preview["models"][0]["Actions"], 4)
        self.assertTrue(ec.start_evidence_reproduction())
        result = self.complete()
        self.assertTrue(result["semantic_match"])
        self.assertIn(result["status"], {"match", "environment_diff"})
        downloaded = json.loads(self.store["ec_download"])
        self.assertEqual(downloaded["checker_input"]["sha256"], self.store["ec_digest"])
        self.assertEqual(downloaded["checker_input"]["filename"], "hermes.zip")
        self.assert_independent()

    def test_experimental_zip_reproduces_only_the_variant_safety_claim(self):
        report = checked_experiment()
        self.assertTrue(ec.set_evidence_input(evidence_zip(report), "variant.zip"))
        preview = ec.evidence_preview(self.store["ec_report"])
        self.assertTrue(preview["experimental"])
        self.assertEqual([row["Model"] for row in preview["models"]], ["Experimental variant"])
        self.assertTrue(ec.start_evidence_reproduction())
        result = self.complete()
        self.assertTrue(result["semantic_match"])
        self.assertIn(result["status"], {"match", "environment_diff"})
        self.assertEqual([row["operation"] for row in result["checks"]], ["variant"])
        self.assertEqual(result["artifact_kind"], "experiment")
        self.assertTrue(result["experiment"]["completion_not_checked"])
        self.assertFalse(result["experiment"]["parent_results_reproduced"])
        self.assertIsNone(self.store["ec_report"]["repaired"])
        self.assert_independent()

    def test_invalid_upload_has_actionable_error_and_no_reusable_old_result(self):
        self.assertTrue(ec.set_evidence_input(encoded(self.hermes)))
        self.store["ec_result"] = {"status": "match"}
        self.assertFalse(ec.set_evidence_input(b'{"schema_version":"unsupported"}', "bad.json"))
        self.assertIn("Unsupported", self.store["ec_error"])
        self.assertIsNone(self.store["ec_report"])
        self.assertIsNone(self.store["ec_result"])
        self.assertIsNone(self.store["ec_download"])
        self.assertFalse(ec.start_evidence_reproduction())
        self.assertNotIn("ec_job", self.store)
        self.assert_independent()

    def test_replacing_upload_cancels_the_real_pending_job(self):
        ec.set_evidence_input(encoded(self.hermes), "first.json")
        ec.start_evidence_reproduction()
        old = self.store["ec_job"]["job"]
        self.assertEqual(poll_job(old)["state"], "running")
        old_generation = self.store["ec_generation"]
        ec.set_evidence_input(encoded(self.safe), "second.json")
        self.assertEqual(poll_job(old)["state"], "cancelled")
        self.assertFalse(old._directory.exists())
        self.assertNotIn("ec_job", self.store)
        self.assertIsNone(self.store["ec_result"])
        self.assertGreater(self.store["ec_generation"], old_generation)
        self.assertEqual(self.store["ec_name"], "second.json")
        self.assert_independent()

    def test_late_completed_old_job_cannot_replace_a_new_recipient(self):
        ec.set_evidence_input(encoded(self.hermes), "first.json")
        ec.start_evidence_reproduction()
        old_snapshot = wait_job(self.store["ec_job"]["job"])
        self.assertEqual(old_snapshot["state"], "completed")
        ec.set_evidence_input(encoded(self.safe), "second.json")
        new_digest = self.store["ec_digest"]
        ec.start_evidence_reproduction()
        new_id = self.store["ec_job"]["job_id"]
        ec._finish_evidence_job(old_snapshot)
        self.assertEqual(self.store["ec_job"]["job_id"], new_id)
        self.assertIsNone(self.store["ec_result"])
        result = self.complete()
        self.assertTrue(result["semantic_match"])
        self.assertEqual(result["checker_input"]["sha256"], new_digest)

    def test_explicit_removal_clears_input_and_cancels_job(self):
        ec.set_evidence_input(encoded(self.hermes))
        ec.start_evidence_reproduction()
        job = self.store["ec_job"]["job"]
        ec.set_evidence_input(None)
        self.assertEqual(poll_job(job)["state"], "cancelled")
        for key in ("ec_report", "ec_name", "ec_digest", "ec_result", "ec_download"):
            self.assertIsNone(self.store[key])
        self.assertNotIn("ec_job", self.store)

    def test_navigation_cancel_retains_input_and_terminal_results_when_idle(self):
        ec.set_evidence_input(encoded(self.hermes), "keep.json")
        ec.start_evidence_reproduction()
        ec.cancel_evidence_job("Left Evidence checker.")
        self.assertIsNotNone(self.store["ec_report"])
        self.assertEqual(self.store["ec_name"], "keep.json")
        self.assertEqual(self.store["ec_result"]["status"], "cancelled")
        ec.start_evidence_reproduction()
        result = self.complete()
        ec.cancel_evidence_job("Left after reproduction.")
        self.assertIs(self.store["ec_result"], result)
        self.assert_independent()

    def test_changed_generation_discards_a_real_completed_result(self):
        ec.set_evidence_input(encoded(self.hermes))
        ec.start_evidence_reproduction()
        job = self.store["ec_job"]["job"]
        snapshot = wait_job(job)
        self.store["ec_generation"] += 1
        ec._finish_evidence_job(snapshot)
        self.assertNotIn("ec_job", self.store)
        self.assertIsNone(self.store["ec_result"])
        self.assertFalse(job._directory.exists())

    def test_timeout_is_downloadable_but_never_a_positive_reproduction(self):
        ec.set_evidence_input(encoded(self.hermes))
        self.store["analysis_timeout_s"] = 0.001
        ec.start_evidence_reproduction()
        result = self.complete()
        self.assertEqual(result["status"], "timed_out")
        self.assertIsNone(result["semantic_match"])
        self.assertFalse(ec.comparison_status(result)["complete_match"])
        self.assertEqual(json.loads(self.store["ec_download"])["status"], "timed_out")

    def test_false_recorded_violation_kind_reproduces_as_mismatch(self):
        tampered = copy.deepcopy(self.hermes)
        tampered["original"]["analysis"]["violation"]["kind"] = "expired_approval"
        self.assertTrue(ec.set_evidence_input(encoded(tampered), "mismatch.json"))
        ec.start_evidence_reproduction()
        result = self.complete()
        self.assertEqual(result["status"], "mismatch")
        self.assertFalse(result["semantic_match"])
        self.assertEqual(ec.comparison_status(result)["formal"], "mismatch")
        self.assertFalse(ec.comparison_status(result)["complete_match"])

    def test_missing_legacy_history_is_not_displayed_as_full_success(self):
        legacy = copy.deepcopy(self.hermes)
        legacy["schema_version"] = "1.0"
        legacy["runtime"] = None
        legacy["original"]["runtime"] = None
        legacy["original"].pop("operation", None)
        self.assertTrue(ec.set_evidence_input(encoded(legacy), "legacy.json"))
        ec.start_evidence_reproduction()
        result = self.complete()
        self.assertEqual(result["status"], "inconclusive")
        self.assertTrue(result["semantic_match"])
        summary = ec.comparison_status(result)
        self.assertEqual(summary["formal"], "match")
        self.assertEqual(summary["environment"], "unavailable")
        self.assertFalse(summary["complete_match"])


class EvidenceCheckerAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = encoded(build_evidence(make_run(read_preset("Hermes · shared route (unsafe)"))))

    def app(self):
        # AppTest does not expose a native upload setter. The same safe input
        # callback is fed bytes before rendering; no parser or solver is mocked.
        source = f'''
import sys
sys.path.insert(0, {str(DEMO_ROOT)!r})
import streamlit as st
from evidence_checker import render_evidence_checker, set_evidence_input
st.session_state.setdefault("scenario_text", "Studio sentinel")
if "ec_fixture_bytes" in st.session_state:
    set_evidence_input(st.session_state.pop("ec_fixture_bytes"), "browser-test.json")
render_evidence_checker()
'''
        app = AppTest.from_string(source, default_timeout=15).run()
        self.assertEqual([error.message for error in app.exception], [])
        return app

    def test_empty_view_has_a_disabled_reproduction_action(self):
        app = self.app()
        self.assertTrue(app.button(key="ec_reproduce").disabled)
        self.assertEqual(app.get("file_uploader")[0].label, "Upload evidence bundle ZIP/JSON")

    def test_experiment_preview_marks_variant_and_unchecked_completion(self):
        app = self.app()
        app.session_state["ec_fixture_bytes"] = evidence_zip(checked_experiment())
        app.run()
        self.assertEqual([error.message for error in app.exception], [])
        self.assertTrue(any("Experimental variant" in item.value
                            and "Completion was not checked" in item.value
                            and "parent completion is not rechecked" in item.value
                            for item in app.info))
        self.assertEqual(list(app.dataframe[0].value["Model"]), ["Experimental variant"])
        self.assertEqual(app.code[0].value, "bind_B → bind_A")
        self.assertEqual(app.session_state["scenario_text"], "Studio sentinel")

    def test_retained_input_real_reproduction_and_clear_widget_lifecycle(self):
        app = self.app()
        app.session_state["ec_fixture_bytes"] = self.payload
        app.run()
        self.assertEqual([error.message for error in app.exception], [])
        digest = app.session_state["ec_digest"]
        # The uploader itself remains empty. A later rerun must not remove the
        # already loaded report, as happens when returning from another mode.
        app.run()
        self.assertEqual(app.session_state["ec_digest"], digest)
        app.button(key="ec_reproduce").click().run()
        deadline = time.monotonic() + 15
        while "ec_job" in app.session_state and time.monotonic() < deadline:
            time.sleep(0.025)
            app.run()
            self.assertEqual([error.message for error in app.exception], [])
        self.assertNotIn("ec_job", app.session_state)
        self.assertTrue(app.session_state["ec_result"]["semantic_match"])
        self.assertEqual(app.session_state["scenario_text"], "Studio sentinel")
        self.assertEqual(len(app.get("download_button")), 1)
        app.button(key="ec_clear").click().run()
        self.assertEqual([error.message for error in app.exception], [])
        self.assertIsNone(app.session_state["ec_report"])
        self.assertIsNone(app.session_state["ec_result"])
        self.assertEqual(app.session_state["ec_uploader_epoch"], 1)
        self.assertTrue(app.button(key="ec_reproduce").disabled)


if __name__ == "__main__":
    unittest.main()
