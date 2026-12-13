"""Result-derived teaching answers never promote a missing or narrower check."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import analysis_service as service
from adapter import read_preset, run_game
from demo_content import get_tour
from demo_summary import build_demo_summary
from experimental_extensions import bsp_run, guided_repair, random_monitor_probability


class DemoSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        original = service.make_run(read_preset("Hermes · shared route (unsafe)"))
        after = service.recheck_repair(original, [("bind_B", "bind_A")])
        cls.hermes = {
            "tour_id": "hermes", "baseline_run": original, "candidate_run": after,
            "nominal_run": service.make_run(original["cfg"], mode="nominal"),
            "selected_edges": after["edges"],
            "game_result": service.stamp_result(original, run_game(original["acts"], original["ttl"], ["session-B"])),
        }
        original = service.make_run(read_preset("Guided repair · E7b workflow 7"))
        found = guided_repair(original["acts"], original["ttl"], max_edges=12)
        after = service.recheck_repair(original, found["edges"], method="guided")
        cls.e7b = {
            "tour_id": "e7b", "baseline_run": original, "candidate_run": after,
            "selected_edges": after["edges"], "game_result": None,
            "scheduler_result": service.stamp_result(original, bsp_run(original["acts"], original["ttl"])),
            "monitor_result": service.stamp_result(original, random_monitor_probability(original["acts"], original["ttl"])),
            "comparison": service.repair_comparison(original, after, include_monitor=True, include_schedule=True),
        }

    def test_hermes_three_answers_match_actual_results_without_recomputation(self):
        session = copy.deepcopy(self.hermes)
        snapshot = copy.deepcopy(session)
        with patch.object(service, "verify", side_effect=AssertionError("Summary must not run verification")), \
             patch.object(service, "all_runs_complete_summary", side_effect=AssertionError("Summary must not check completion")):
            summary = build_demo_summary(session)
        self.assertEqual(session, snapshot)
        self.assertEqual(summary["title"], "What this run established")
        self.assertEqual([item["question"] for item in summary["answers"]], list(get_tour("hermes").questions))
        self.assertIn(session["baseline_run"]["result"].violation.kind, summary["answers"][0]["answer"])
        self.assertIn("session-B can force", summary["answers"][1]["answer"])
        self.assertIn(session["game_result"]["semantics"], summary["answers"][1]["details"][0])
        self.assertIn("Repaired-model forceability was not checked", summary["answers"][1]["scope"])
        self.assertIn("every maximal run completes all actions", summary["answers"][2]["answer"])

    def test_safe_result_does_not_invent_a_witness_or_forceability(self):
        safe = service.make_run(read_preset("Safe purchase"))
        summary = build_demo_summary({"tour_id": "hermes", "baseline_run": safe})
        self.assertEqual(summary["answers"][0]["answer"], "No reachable violation in the full finite model.")
        self.assertIn("Not checked", summary["answers"][1]["answer"])
        self.assertIn("Not established", summary["answers"][2]["answer"])

    def test_a_real_losing_game_uses_its_actual_coalition_and_idle_semantics(self):
        session = copy.deepcopy(self.hermes)
        run = session["baseline_run"]
        game = run_game(run["acts"], run["ttl"], [], idle="resume")
        self.assertFalse(game["forceable"])
        session["game_result"] = service.stamp_result(run, game)
        answer = build_demo_summary(session)["answers"][1]
        self.assertIn("cannot force", answer["answer"])
        self.assertIn("empty coalition", answer["answer"])
        self.assertIn("other coalitions were not checked", answer["answer"])
        self.assertFalse(answer["answer"].startswith("No."))
        self.assertIn("resuming idle", answer["details"][0])

    def test_missing_and_stale_game_results_are_not_inferred_from_witness(self):
        for stale in (None, {**self.hermes["game_result"], "input_hash": "other-input"}):
            session = {**self.hermes, "game_result": stale}
            answer = build_demo_summary(session)["answers"][1]
            self.assertIn("Not checked", answer["answer"])

    def test_changed_selection_or_missing_completion_rejects_repair_conclusion(self):
        for key in ("selection", "completion"):
            session = copy.deepcopy(self.hermes)
            if key == "selection":
                session["selected_edges"] = [("dangerous_A", "bind_B")]
            else:
                session["candidate_run"]["completion_verified"] = False
            self.assertIn("Not established", build_demo_summary(session)["answers"][2]["answer"])

    def test_nominal_and_bounded_runs_do_not_become_full_safety_claims(self):
        for mode, bound in (("nominal", None), ("bounded", 1)):
            run = service.make_run(self.hermes["baseline_run"]["cfg"], mode=mode, bound=bound)
            summary = build_demo_summary({"tour_id": "hermes", "baseline_run": run})
            self.assertIn("Not checked", summary["answers"][0]["answer"])

    def test_e7b_uses_actual_schedule_monitor_and_model_time_values(self):
        session = copy.deepcopy(self.e7b)
        summary = build_demo_summary(session)
        self.assertEqual([item["question"] for item in summary["answers"]], list(get_tour("e7b").questions))
        pair = session["comparison"]["monitor"]
        for side in ("before", "after"):
            self.assertIn(f"{100 * pair[side]['abort_probability']:.2f}%", summary["answers"][1]["answer"])
            self.assertIn(f"{100 * pair[side]['partial_after_effect_probability']:.2f}%", summary["answers"][1]["details"][0])
        self.assertIn("uniform enabled-action choices", summary["answers"][1]["scope"])
        self.assertIn("blocks the unsafe effect", summary["answers"][1]["scope"])
        schedule = session["scheduler_result"]
        if schedule["violation"]:
            self.assertIn(schedule["violation"], summary["answers"][0]["answer"])
        self.assertIn("not an all-interleavings proof", summary["answers"][0]["scope"])
        after = session["candidate_run"]
        self.assertIn(f"{after['critical_path_before']:g} → {after['critical_path_after']:g}", summary["answers"][2]["answer"])
        self.assertIn(f"{100 * after['relative_cost']:+.1f}%", summary["answers"][2]["answer"])
        self.assertIn("not measured deployment latency", summary["answers"][2]["scope"])
        self.assertIn("Forceability: not checked", summary["scope"])

    def test_stale_comparison_does_not_attribute_after_metrics_to_current_repair(self):
        session = copy.deepcopy(self.e7b)
        session["comparison"]["monitor"]["after"]["model_hash"] = "other-model"
        session["comparison"]["scheduler"]["after"]["input_hash"] = "other-input"
        summary = build_demo_summary(session)
        self.assertIn("Repaired refusal: Not checked", summary["answers"][1]["answer"])
        self.assertEqual(summary["answers"][0]["details"][0], "Repaired E3 schedule: Not checked.")
        self.assertIn(f"{100 * session['monitor_result']['abort_probability']:.2f}%", summary["answers"][1]["answer"])

    def test_zero_model_time_cost_does_not_invent_a_percentage(self):
        session = copy.deepcopy(self.hermes)
        session["tour_id"] = "e7b"
        self.assertEqual(session["candidate_run"]["critical_path_before"], 0)
        answer = build_demo_summary(session)["answers"][2]["answer"]
        self.assertIn("0 → 0 model-time units", answer)
        self.assertIn("undefined", answer)
        self.assertNotIn("+0.0%", answer)


if __name__ == "__main__":
    unittest.main()
