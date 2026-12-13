"""Experiment-only evidence: actual variants, exact parent links and honest scope."""
from __future__ import annotations

import copy
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import analysis_service as service
import provenance
import reproduction
from adapter import read_preset
from evidence import build_evidence, evidence_zip, run_summary
from experiment import accept_variant_result, added_prerequisites, make_variant
from experiment_evidence import build_experiment_evidence
from experimental_extensions import guided_repair


class ExperimentEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = service.make_run(read_preset("Hermes · shared route (unsafe)"))
        cls.after = service.recheck_repair(cls.original, [("bind_B", "bind_A")])
        cls.variant = make_variant(cls.original, cls.after, ("bind_B", "bind_A"))
        accept_variant_result(cls.variant, service.make_run(cls.variant["source"]))
        cls.report = build_experiment_evidence(cls.original, cls.after, cls.variant)

    def test_real_hermes_variant_zip_replays_its_own_safety_only(self):
        data = evidence_zip(self.report)
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(set(archive.namelist()), {
                "original.json", "variant.json", "report.json", "summary.txt", "summary.html"})
            self.assertEqual(json.loads(archive.read("variant.json")), self.variant["cfg"])
            self.assertEqual(archive.read("variant.json"), archive.read("original.json"))
        loaded = reproduction.load_evidence(data)
        # Parent completion is a historical context fact, never work performed
        # by the variant replay.
        with patch.object(reproduction, "recheck_repair", side_effect=AssertionError("No parent replay")), \
             patch.object(service, "all_runs_complete_summary", side_effect=AssertionError("No completion check")):
            result = reproduction.reproduce_report(loaded)
        self.assertEqual(result["status"], "match", result)
        self.assertEqual(result["artifact_kind"], "experiment")
        self.assertEqual([item["operation"] for item in result["checks"]], ["variant"])
        self.assertEqual([item["operation"] for item in result["environment_checks"]], ["variant"])
        self.assertTrue(result["experiment"]["completion_not_checked"])
        self.assertFalse(result["experiment"]["parent_results_reproduced"])
        self.assertFalse(loaded["original"]["analysis"]["safe_within_bound"])
        self.assertIsNone(loaded["repaired"])
        self.assertIsNone(loaded["repair"])
        self.assertIn("NOT CHECKED", run_summary(loaded))
        self.assertIn("NOT REPRODUCED", run_summary(loaded))

    def test_real_e7b_variant_preserves_remaining_edges_and_reproduces(self):
        original = service.make_run(read_preset("Guided repair · E7b workflow 7"))
        found = guided_repair(original["acts"], original["ttl"], max_edges=12)
        after = service.recheck_repair(original, found["edges"], method="guided")
        edges = added_prerequisites(original, after)
        self.assertGreater(len(edges), 1)
        variant = make_variant(original, after, edges[0])
        accept_variant_result(variant, service.make_run(variant["source"]))
        report = build_experiment_evidence(original, after, variant)
        result = reproduction.reproduce_report(reproduction.load_evidence(evidence_zip(report)))
        self.assertEqual(result["status"], "match", result)
        self.assertEqual(report["experiment"]["removed_edge"], list(edges[0]))
        self.assertEqual(report["original"]["analysis"]["safe_within_bound"],
                         variant["run"]["result"].safe_within_bound)
        for before, target in edges[1:]:
            action = next(item for item in report["original"]["model"]["actions"] if item["name"] == target)
            self.assertIn(before, action.get("requires", []))

    def test_safe_variant_still_makes_no_completion_or_accepted_repair_claim(self):
        after = service.recheck_repair(self.original, [("bind_B", "bind_A"), ("cap_A", "bind_B")])
        variant = make_variant(self.original, after, ("cap_A", "bind_B"))
        accept_variant_result(variant, service.make_run(variant["source"]))
        self.assertTrue(variant["run"]["result"].safe_within_bound)
        report = build_experiment_evidence(self.original, after, variant)
        with patch.object(service, "all_runs_complete_summary", side_effect=AssertionError("No completion check")):
            result = reproduction.reproduce_report(report)
        self.assertEqual(result["status"], "match", result)
        self.assertTrue(report["original"]["completion_not_checked"])
        self.assertNotIn("completion_verified", report["original"])
        self.assertIsNone(report["repaired"])

    def test_export_does_not_compute_recapture_or_mutate_accepted_evidence(self):
        original_cfg = copy.deepcopy(self.original["cfg"])
        accepted_cfg = copy.deepcopy(self.after["cfg"])
        runtime = copy.deepcopy(self.variant["run"]["runtime"])
        accepted_report = build_evidence(self.original, after=self.after)
        accepted_snapshot = copy.deepcopy(accepted_report)
        accepted_bytes = evidence_zip(accepted_report)
        with patch.object(provenance, "capture_runtime", side_effect=AssertionError("No invented metadata")), \
             patch.object(service, "make_run", side_effect=AssertionError("No solver during export")), \
             patch.object(service, "all_runs_complete_summary", side_effect=AssertionError("No completion check")):
            report = build_experiment_evidence(self.original, self.after, self.variant)
            evidence_zip(report)
        self.assertEqual(self.original["cfg"], original_cfg)
        self.assertEqual(self.after["cfg"], accepted_cfg)
        self.assertEqual(report["original"]["runtime"], provenance.export_runtime(runtime))
        self.assertEqual(report["original"]["operation"], self.variant["run"]["operation"])
        self.assertEqual(accepted_report, accepted_snapshot)
        self.assertEqual(reproduction.load_evidence(accepted_bytes), accepted_snapshot)
        self.assertNotIn("experiment", accepted_report)
        self.assertEqual(accepted_report["artifact_kind"], "analysis")
        with ZipFile(io.BytesIO(accepted_bytes)) as archive:
            self.assertIn("repaired.json", archive.namelist())
            self.assertNotIn("variant.json", archive.namelist())

    def test_unverified_stale_and_limited_results_are_rejected(self):
        variants = []
        unverified = copy.deepcopy(self.variant)
        unverified["run"] = None
        variants.append(unverified)
        failed = copy.deepcopy(self.variant)
        failed["error"] = "The job timed out."
        variants.append(failed)
        stale = copy.deepcopy(self.variant)
        stale["accepted_model_hash"] = "0" * 64
        variants.append(stale)
        stale_source = copy.deepcopy(self.variant)
        stale_source["source"] = json.dumps(self.after["cfg"])
        variants.append(stale_source)
        no_result = copy.deepcopy(self.variant)
        no_result["run"]["result"] = None
        variants.append(no_result)
        for mode in ("bounded", "nominal"):
            limited = copy.deepcopy(self.variant)
            limited["run"] = service.make_run(limited["source"], mode=mode)
            variants.append(limited)
        for index, variant in enumerate(variants):
            with self.subTest(case=index), self.assertRaises(ValueError):
                build_experiment_evidence(self.original, self.after, variant)

    def test_missing_runtime_or_operation_cannot_be_manufactured_at_export(self):
        for field in ("runtime", "operation"):
            variant = copy.deepcopy(self.variant)
            variant["run"].pop(field)
            with self.subTest(field=field), self.assertRaises(ValueError):
                build_experiment_evidence(self.original, self.after, variant)

    def test_context_tampering_and_scope_escalation_are_rejected(self):
        mutations = [
            lambda r: r["experiment"].update(base_model_hash="0" * 64),
            lambda r: r["experiment"].update(accepted_model_hash="0" * 64),
            lambda r: r["experiment"].update(variant_model_hash="0" * 64),
            lambda r: r["experiment"].update(removed_edge=["cap_A", "dangerous_A"]),
            lambda r: r["experiment"]["accepted_repair"].update(edges=[]),
            lambda r: r["experiment"]["original_model"]["model"].update(approval_ttl=999),
            lambda r: r["experiment"].update(completion_not_checked=False),
            lambda r: r["experiment"].update(parent_results_reproduced=True),
            lambda r: r["original"].update(completion_verified=True),
            lambda r: r.update(artifact_kind="analysis"),
            lambda r: r.update(schema_version="1.1"),
        ]
        for index, mutate in enumerate(mutations):
            report = copy.deepcopy(self.report)
            mutate(report)
            with self.subTest(case=index), self.assertRaises(reproduction.EvidenceValidationError):
                reproduction.load_evidence(json.dumps(report).encode())
            self.assertEqual(reproduction.reproduce_report(report)["status"], "error")

    def test_additional_model_edit_is_rejected_even_with_fresh_valid_safety_result(self):
        variant = copy.deepcopy(self.variant)
        variant["cfg"]["approval_ttl"] += 1
        variant["source"] = json.dumps(variant["cfg"])
        variant["run"] = service.make_run(variant["source"])
        variant["variant_model_hash"] = variant["run"]["model_hash"]
        with self.assertRaisesRegex(ValueError, "beyond the recorded removed prerequisite"):
            build_experiment_evidence(self.original, self.after, variant)

    def test_variant_alias_is_required_and_hash_checked_without_relaxing_zip_rules(self):
        with ZipFile(io.BytesIO(evidence_zip(self.report))) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        for mutation, message in (
            (lambda d: d.pop("variant.json"), "variant is missing"),
            (lambda d: d.update({"variant.json": b"{}"}), "variant.json does not match"),
            (lambda d: d.update({"../variant.json": b"{}"}), "unsafe ZIP path"),
        ):
            altered = dict(members)
            mutation(altered)
            buffer = io.BytesIO()
            with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
                for name, data in altered.items():
                    archive.writestr(name, data)
            with self.subTest(message=message), self.assertRaisesRegex(reproduction.EvidenceValidationError, message):
                reproduction.load_evidence(buffer.getvalue())

    def test_forged_variant_verdict_is_detected_by_actual_reproduction(self):
        report = copy.deepcopy(self.report)
        report["original"]["analysis"].update(safe_within_bound=True, violation=None,
                                                verdict="no_reachable_violation")
        # A third-party data report is not authenticated merely by valid hashes.
        loaded = reproduction.load_evidence(json.dumps(report).encode())
        result = reproduction.reproduce_report(loaded)
        self.assertEqual(result["status"], "mismatch", result)
        self.assertFalse(result["semantic_match"])


if __name__ == "__main__":
    unittest.main()
