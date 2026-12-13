"""Regression checks for shared operations, result provenance and evidence."""
import copy
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import adapter
import analysis_service as service
from evidence import build_evidence, evidence_zip, run_summary


class AnalysisServiceTests(unittest.TestCase):
    def setUp(self):
        self.source = adapter.read_preset("Hermes · shared route (unsafe)")

    def baseline(self):
        return service.make_run(self.source)

    def repaired(self, run):
        return service.recheck_repair(run, [("bind_B", "bind_A")])

    def test_modes_preserve_actual_search_scope(self):
        full = self.baseline()
        bounded = service.make_run(self.source, mode="bounded", bound=2)
        nominal = service.make_run(self.source, mode="nominal")
        self.assertIsNotNone(full["result"].violation)
        self.assertIsNone(bounded["result"].violation)
        self.assertIsNone(nominal["result"].violation)
        self.assertFalse(bounded["nominal"])
        self.assertTrue(nominal["nominal"])
        self.assertEqual(full["model_hash"], bounded["model_hash"])
        for limited in (bounded, nominal):
            report = build_evidence(limited)
            self.assertFalse(report["original"]["analysis"]["full_finite_model_check"])
            self.assertEqual(report["original"]["analysis"]["verdict"], "no_violation_in_limited_check")
            self.assertIn("not a complete model-safety claim", run_summary(report))

    def test_invalid_mode_and_bound_are_rejected(self):
        for mode, bound in (("unknown", None), ("exhaustive", 2),
                            ("bounded", 0), ("bounded", True), ("bounded", 99)):
            with self.subTest(mode=mode, bound=bound), self.assertRaises(ValueError):
                service.make_run(self.source, mode=mode, bound=bound)

    def test_idle_semantics_reach_minimal_coalition_solver(self):
        run = self.baseline()
        with patch.object(adapter, "minimal_subversive_coalitions", return_value=((), 3)) as solver:
            result = adapter.run_minimal_coalitions(run["acts"], run["ttl"], idle="resume")
        self.assertEqual(solver.call_args.kwargs["idle"], "resume")
        self.assertEqual(result["idle"], "resume")
        self.assertTrue(result["require_progress"])
        self.assertIn("resuming", result["semantics"])
        self.assertEqual(result["input_hash"], run["input_hash"])

    def test_game_has_explicit_semantics_and_provenance(self):
        run = self.baseline()
        result = adapter.run_game(run["acts"], run["ttl"], ["session-B"], idle="resume")
        self.assertEqual(result["idle"], "resume")
        self.assertEqual(result["input_hash"], run["input_hash"])
        with self.assertRaises(ValueError):
            adapter.run_game(run["acts"], run["ttl"], [], idle="unknown")

    def test_repair_record_is_normalised_and_original_is_unchanged(self):
        run = self.baseline()
        original = copy.deepcopy(run["cfg"])
        for method in ("single-edge", "guided"):
            after = service.recheck_repair(run, [["bind_B", "bind_A"]], method=method)
            self.assertEqual(after["edges"], [("bind_B", "bind_A")])
            self.assertNotIn("edge", after)
            self.assertEqual(after["method"], method)
            self.assertEqual(after["base_model_hash"], run["model_hash"])
            self.assertNotEqual(after["model_hash"], run["model_hash"])
            self.assertTrue(after["completion_verified"])
            self.assertTrue(after["result"].safe_within_bound)
            self.assertFalse(after["nominal"])
            self.assertEqual(after["bound"], len(after["acts"]))
        self.assertEqual(run["cfg"], original)

    def test_unsafe_and_noncompleting_repairs_are_not_accepted(self):
        with self.assertRaisesRegex(ValueError, "reachable policy violation"):
            service.recheck_repair(self.baseline(), [])
        deadlock = {"approval_ttl": 30, "actions": [
            {"name": "first", "actor": "a", "kind": "request", "obj": "x"},
            {"name": "second", "actor": "b", "kind": "request", "obj": "x"}]}
        run = service.make_run(deadlock)
        self.assertTrue(run["result"].safe_within_bound)
        with self.assertRaisesRegex(ValueError, "not every maximal run completes"):
            service.recheck_repair(run, [])

    def test_comparison_only_computes_requested_extras(self):
        run = self.baseline()
        after = self.repaired(run)
        with patch.object(service, "random_monitor_probability", wraps=service.random_monitor_probability) as monitor:
            with patch.object(service, "bsp_run", wraps=service.bsp_run) as scheduler:
                empty = service.repair_comparison(run, after)
                self.assertIsNone(empty["monitor"])
                self.assertIsNone(empty["scheduler"])
                monitor.assert_not_called()
                scheduler.assert_not_called()
                comparison = service.repair_comparison(run, after, include_monitor=True, include_schedule=True)
                self.assertEqual(monitor.call_count, 2)
                self.assertEqual(scheduler.call_count, 2)
        self.assertEqual(comparison["monitor"]["before"]["model_hash"], run["model_hash"])
        self.assertEqual(comparison["monitor"]["after"]["model_hash"], after["model_hash"])
        report = build_evidence(run, after=after, comparison=comparison)
        self.assertIsNotNone(report["comparison"]["scheduler"]["after"])

    def test_export_contains_actual_repaired_model_and_recheck(self):
        run = self.baseline()
        after = self.repaired(run)
        game = adapter.run_game(run["acts"], run["ttl"], ["session-B"])
        minimal = adapter.run_minimal_coalitions(run["acts"], run["ttl"])
        report = build_evidence(run, after=after, game=game, minimal=minimal)
        self.assertEqual(report["studio_version"], "4.3")
        self.assertIsNotNone(report["original"]["analysis"]["violation"])
        self.assertIsNone(report["repaired"]["analysis"]["violation"])
        self.assertEqual(report["repaired"]["analysis"]["explored_states"], after["result"].explored_states)
        self.assertTrue(report["repaired"]["completion_verified"])
        with ZipFile(io.BytesIO(evidence_zip(report))) as archive:
            self.assertEqual(set(archive.namelist()),
                             {"original.json", "repaired.json", "report.json", "summary.txt", "summary.html"})
            self.assertEqual(json.loads(archive.read("repaired.json")), after["cfg"])
            self.assertEqual(json.loads(archive.read("original.json")), run["cfg"])
            self.assertIn("RECHECKED REPAIR", archive.read("summary.txt").decode())
        self.assertEqual(report["minimal_coalitions"]["idle"], "halt")

    def test_bundle_without_repair_does_not_invent_one(self):
        report = build_evidence(self.baseline())
        with ZipFile(io.BytesIO(evidence_zip(report))) as archive:
            self.assertNotIn("repaired.json", archive.namelist())
        self.assertIsNone(report["repair"])
        self.assertIsNone(report["repaired"])

    def test_stale_result_and_missing_provenance_are_rejected(self):
        run = self.baseline()
        other = service.make_run(adapter.read_preset("Safe purchase"))
        stale = adapter.run_game(other["acts"], other["ttl"], [])
        with self.assertRaisesRegex(ValueError, "different model"):
            build_evidence(run, game=stale)
        with self.assertRaisesRegex(ValueError, "no model provenance"):
            build_evidence(run, scheduler={"violation": None})
        with self.assertRaisesRegex(ValueError, "different model"):
            service.stamp_result(run, stale)

    def test_repair_and_comparison_must_match_original(self):
        run = self.baseline()
        after = self.repaired(run)
        wrong = copy.deepcopy(after)
        wrong["base_model_hash"] = "wrong"
        with self.assertRaisesRegex(ValueError, "different original model"):
            build_evidence(run, after=wrong)
        comparison = service.repair_comparison(run, after)
        comparison["model_hash"] = "wrong"
        with self.assertRaisesRegex(ValueError, "different model pair"):
            build_evidence(run, after=after, comparison=comparison)
        wrong_edges = copy.deepcopy(after)
        wrong_edges["edges"] = []
        with self.assertRaisesRegex(ValueError, "edges do not produce"):
            build_evidence(run, after=wrong_edges)

    def test_mutated_model_does_not_retain_old_analysis(self):
        run = self.baseline()
        run["cfg"]["approval_ttl"] = 99
        with self.assertRaisesRegex(ValueError, "model hash"):
            build_evidence(run)

    def test_stamping_and_evidence_do_not_mutate_inputs(self):
        run = self.baseline()
        payload = {"trace": [{"action": "example"}]}
        stamped = service.stamp_result(run, payload)
        stamped["trace"][0]["action"] = "changed"
        self.assertEqual(payload["trace"][0]["action"], "example")
        report = build_evidence(run)
        report["original"]["model"]["approval_ttl"] = 999
        self.assertEqual(run["cfg"]["approval_ttl"], 30)

    def test_html_summary_escapes_model_derived_text(self):
        report = build_evidence(self.baseline())
        report["original"]["analysis"]["violation"]["message"] = '<script>alert("x")</script>'
        with ZipFile(io.BytesIO(evidence_zip(report))) as archive:
            page = archive.read("summary.html").decode()
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)


if __name__ == "__main__":
    unittest.main()
