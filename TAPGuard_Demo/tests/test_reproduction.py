"""End-to-end evidence replay, historical metadata, tampering and safe archives."""
import copy
import hashlib
import io
import json
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import adapter
import analysis_service as service
import provenance
import reproduction
from evidence import build_evidence, evidence_zip
from experimental_extensions import bsp_run, guided_repair, random_monitor_probability


def stamped_operation(run, name, parameters, function):
    runtime = provenance.capture_runtime()
    return service.stamp_result(run, function(), operation=name, parameters=parameters, runtime=runtime)


class EvidenceReproductionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline_run = service.make_run(adapter.read_preset("Hermes · shared route (unsafe)"))
        cls.after = service.recheck_repair(cls.baseline_run, [("bind_B", "bind_A")])
        run = cls.baseline_run
        game = stamped_operation(run, "coalition_game", {"coalition": ["session-B"], "idle": "resume", "require_progress": True},
            lambda: adapter.run_game(run["acts"], run["ttl"], ["session-B"], idle="resume"))
        minimal = stamped_operation(run, "minimal_coalitions", {"idle": "resume", "require_progress": True, "max_size": None},
            lambda: adapter.run_minimal_coalitions(run["acts"], run["ttl"], idle="resume"))
        cls.report = build_evidence(run, after=cls.after, game=game, minimal=minimal,
            comparison=service.repair_comparison(run, cls.after, include_monitor=True, include_schedule=True))

    def test_actual_hermes_zip_round_trip_reproduces_every_recorded_operation(self):
        loaded = reproduction.load_evidence(evidence_zip(self.report))
        result = reproduction.reproduce_report(loaded)
        self.assertEqual(result["status"], "match", result)
        self.assertTrue(result["semantic_match"])
        operations = {item["operation"] for item in result["checks"]}
        self.assertTrue({"original", "repaired", "coalition_game", "minimal_coalitions",
                         "repair_comparison.monitor.before", "repair_comparison.scheduler.after"} <= operations)

    def test_actual_e7b_guided_search_and_optional_analyses_round_trip(self):
        run = service.make_run(adapter.read_preset("Guided repair · E7b workflow 7"))
        guided = stamped_operation(run, "guided_repair", {"max_edges": 12},
                                   lambda: guided_repair(run["acts"], run["ttl"], max_edges=12))
        after = service.recheck_repair(run, guided["edges"], method="guided")
        scheduler = stamped_operation(run, "scheduler", {"algorithm": "E3"}, lambda: bsp_run(run["acts"], run["ttl"]))
        monitor = stamped_operation(run, "monitor", {"scheduler": "uniform_enabled"}, lambda: random_monitor_probability(run["acts"], run["ttl"]))
        report = build_evidence(run, after=after, guided=guided, scheduler=scheduler, monitor=monitor,
            comparison=service.repair_comparison(run, after, include_monitor=True, include_schedule=True))
        result = reproduction.reproduce_report(reproduction.load_evidence(evidence_zip(report)))
        self.assertEqual(result["status"], "match", result)
        self.assertIn("guided_repair", [item["operation"] for item in result["checks"]])

    def test_nominal_and_short_bound_replay_the_recorded_scope(self):
        source = adapter.read_preset("Hermes · shared route (unsafe)")
        for mode, bound in (("nominal", None), ("bounded", 2)):
            with self.subTest(mode=mode):
                report = build_evidence(service.make_run(source, mode=mode, bound=bound))
                result = reproduction.reproduce_report(report)
                self.assertEqual(result["status"], "match", result)
                self.assertEqual(result["checks"][0]["actual"]["mode"], mode)

    def test_runtime_is_captured_during_the_run_and_is_not_recreated_by_export(self):
        with patch.object(service, "capture_runtime", wraps=provenance.capture_runtime) as capture:
            run = service.make_run(adapter.read_preset("Safe purchase"))
            self.assertEqual(capture.call_count, 1)
        recorded = copy.deepcopy(run["runtime"])
        with patch.object(provenance, "capture_runtime", side_effect=AssertionError("Export must not manufacture history")):
            report = build_evidence(run)
        self.assertEqual(report["original"]["runtime"], provenance.export_runtime(recorded))
        self.assertEqual(report["runtime"], provenance.export_runtime(recorded))
        self.assertEqual(report["original"]["operation"]["parameters"]["bound"], len(run["acts"]))
        self.assertEqual(recorded["python"]["version"], ".".join(map(str, sys.version_info[:3])))
        self.assertEqual(recorded["core_details"]["root"], str(adapter.ROOT.resolve()))
        self.assertEqual(recorded["core"]["manifest_check"], "verified")
        self.assertTrue(recorded["loaded_core_matches_selected_root"])

    def test_export_strips_local_host_paths_without_changing_historical_identity(self):
        run = copy.deepcopy(self.baseline_run)
        runtime = run["runtime"]
        runtime["python_executable"] = "/Users/private-presenter/venv/bin/python"
        runtime["core_details"]["root"] = "/Users/private-presenter/TAPGuard"
        runtime["loaded_core_paths"] = {"tapguard.explorer": "/Users/private-presenter/TAPGuard/tapguard/explorer.py"}
        original_time = runtime["captured_at_utc"]
        with patch.object(provenance, "capture_runtime", side_effect=AssertionError("No export-time capture")):
            report = build_evidence(run)
        public = report["original"]["runtime"]
        self.assertNotIn("private-presenter", json.dumps(report))
        self.assertNotIn("python_executable", public)
        self.assertNotIn("root", public["core_details"])
        self.assertNotIn("loaded_core_paths", public)
        self.assertEqual(public["loaded_core_modules"], ["tapguard.explorer"])
        self.assertEqual(public["captured_at_utc"], original_time)
        self.assertEqual(public["fingerprint"], runtime["fingerprint"])
        self.assertIn("private-presenter", runtime["python_executable"])
        provenance.validate_runtime(public)
        result = reproduction.reproduce_report(report)
        self.assertEqual(result["status"], "match", result)
        self.assertNotIn("python_executable", result["current_runtime"])

    def test_changed_runtime_is_distinguished_from_a_semantic_mismatch(self):
        report = build_evidence(self.baseline_run)
        different = copy.deepcopy(self.baseline_run["runtime"])
        different["platform"]["system"] = "Different operating system"
        fields = ("python", "platform", "dependencies", "core", "studio", "loaded_core_matches_selected_root")
        different["fingerprint"] = provenance._digest({field: different[field] for field in fields})
        with patch.object(service, "capture_runtime", return_value=different):
            result = reproduction.reproduce_report(report)
        self.assertEqual(result["status"], "environment_diff", result)
        self.assertTrue(result["semantic_match"])
        self.assertEqual(reproduction.result_exit_code(result), 0)

    def test_legacy_1_0_never_invents_historical_runtime(self):
        report = copy.deepcopy(self.report)
        def strip(value):
            if isinstance(value, dict):
                for key in ("runtime", "runtime_status", "operation"):
                    value.pop(key, None)
                for key, item in value.items():
                    if key != "model":  # action.operation is actual model data
                        strip(item)
            elif isinstance(value, list):
                for item in value:
                    strip(item)
        strip(report)
        report.update(schema_version="1.0", studio_version="4.1")
        result = reproduction.reproduce_report(reproduction.load_evidence(evidence_zip(report)))
        self.assertEqual(result["status"], "inconclusive", result)
        self.assertTrue(result["semantic_match"])
        self.assertTrue(all(item["status"] == "unavailable" for item in result["environment_checks"]))
        self.assertEqual(reproduction.result_exit_code(result), 3)

    def test_schema_1_1_standard_reports_remain_readable_without_artifact_kind(self):
        report = copy.deepcopy(self.report)
        report.update(schema_version="1.1", studio_version="4.2")
        report.pop("artifact_kind", None)
        loaded = reproduction.load_evidence(evidence_zip(report))
        self.assertEqual(loaded["schema_version"], "1.1")
        result = reproduction.reproduce_report(loaded)
        self.assertEqual(result["status"], "match", result)
        self.assertEqual(result["artifact_kind"], "analysis")

    def test_missing_guided_parameters_are_explicitly_inconclusive(self):
        run = self.baseline_run
        raw = guided_repair(run["acts"], run["ttl"])
        result = reproduction.reproduce_report(build_evidence(run, guided=service.stamp_result(run, raw)))
        self.assertEqual(result["status"], "inconclusive")
        self.assertTrue(any(item["operation"] == "guided_repair" and item["status"] == "inconclusive"
                            for item in result["checks"]))

    def test_hash_and_archive_model_tampering_are_rejected(self):
        report = copy.deepcopy(self.report)
        report["original"]["model"]["approval_ttl"] += 1
        with self.assertRaisesRegex(reproduction.EvidenceValidationError, "hash mismatch"):
            reproduction.load_evidence(json.dumps(report).encode())
        damaged = self.zip_with({"report.json": json.dumps(self.report), "original.json": "{}",
                                 "repaired.json": json.dumps(self.report["repaired"]["model"])})
        with self.assertRaisesRegex(reproduction.EvidenceValidationError, "original.json does not match"):
            reproduction.load_evidence(damaged)

    def test_tampered_game_verdict_and_formal_witness_time_are_detected(self):
        report = copy.deepcopy(self.report)
        report["game"]["forceable"] = not report["game"]["forceable"]
        result = reproduction.reproduce_report(report)
        self.assertEqual(result["status"], "mismatch", result)
        self.assertFalse(result["semantic_match"])
        report = build_evidence(self.baseline_run)
        report["original"]["analysis"]["violation"]["trace"][0]["time"] = 99
        self.assertEqual(reproduction.reproduce_report(report)["status"], "mismatch")

    def test_completion_rejection_is_a_mismatch_not_a_successful_replay(self):
        with patch.object(service, "all_runs_complete_summary", return_value=False):
            result = reproduction.reproduce_report(self.report)
        self.assertEqual(result["status"], "mismatch", result)
        repaired = next(item for item in result["checks"] if item["operation"] == "repaired")
        self.assertFalse(repaired["actual"]["accepted"])

    def test_export_times_and_exploration_counts_are_not_semantic_comparisons(self):
        report = copy.deepcopy(self.report)
        report["created_at_utc"] = "1900-01-01T00:00:00Z"
        report["original"]["analysis"]["explored_states"] = 9999999
        report["repaired"]["analysis"]["explored_states"] = 1
        report["game"]["game_nodes"] = 9999999
        result = reproduction.reproduce_report(report)
        self.assertEqual(result["status"], "match", result)

    def test_mismatched_operation_parameters_and_runtime_fingerprint_are_rejected(self):
        report = copy.deepcopy(self.report)
        report["game"]["operation"]["parameters"]["idle"] = "halt"
        with self.assertRaisesRegex(reproduction.EvidenceValidationError, "parameter idle"):
            reproduction.load_evidence(json.dumps(report).encode())
        report = copy.deepcopy(self.report)
        report["original"]["runtime"]["python"]["version"] = "0.0.0"
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            reproduction.load_evidence(json.dumps(report).encode())

    @staticmethod
    def zip_with(members):
        buffer = io.BytesIO()
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
            for name, content in members.items():
                archive.writestr(name, content)
        return buffer.getvalue()

    def test_zip_traversal_duplicates_symlinks_and_oversized_members_are_rejected(self):
        for name in ("../report.json", "/report.json", "nested/report.json", "C:\\report.json"):
            with self.subTest(name=name), self.assertRaisesRegex(reproduction.EvidenceValidationError, "unsafe ZIP path"):
                reproduction.load_evidence(self.zip_with({name: "{}"}))
        buffer = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with ZipFile(buffer, "w") as archive:
                archive.writestr("report.json", "{}")
                archive.writestr("report.json", "{}")
        with self.assertRaisesRegex(reproduction.EvidenceValidationError, "Duplicate ZIP member"):
            reproduction.load_evidence(buffer.getvalue())
        info = ZipInfo("report.json")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        buffer = io.BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr(info, "outside-file")
        with self.assertRaisesRegex(reproduction.EvidenceValidationError, "regular data file"):
            reproduction.load_evidence(buffer.getvalue())
        with patch.object(reproduction, "MAX_MEMBER_BYTES", 64):
            with self.assertRaisesRegex(reproduction.EvidenceValidationError, "8 MiB limit"):
                reproduction.load_evidence(self.zip_with({"report.json": "x" * 128}))

    def test_duplicate_json_keys_nonfinite_numbers_and_unsupported_schema_are_rejected(self):
        for raw in (b'{"schema_version":"1.1","schema_version":"1.0"}', b'{"bad":NaN}'):
            with self.assertRaises(reproduction.EvidenceValidationError):
                reproduction.load_evidence(raw)
        report = copy.deepcopy(self.report)
        report["schema_version"] = "999"
        with self.assertRaisesRegex(reproduction.EvidenceValidationError, "Unsupported"):
            reproduction.load_evidence(json.dumps(report).encode())

    def test_core_fingerprint_checks_selected_directory_without_executing_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "do_not_execute.py"
            source.write_text('raise RuntimeError("must not execute")\n')
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            (root / "MANIFEST.sha256").write_text(f"{digest}  do_not_execute.py\n")
            original = provenance.core_fingerprint(root)
            self.assertEqual(original["manifest_check"], "verified")
            with patch.object(adapter, "ROOT", root):
                captured = provenance.capture_runtime()
            self.assertEqual(captured["core_details"]["root"], str(root.resolve()))
            self.assertFalse(captured["loaded_core_matches_selected_root"])
            source.write_text("# changed source\n")
            changed = provenance.core_fingerprint(root)
            self.assertEqual(changed["manifest_check"], "mismatch")
            self.assertNotEqual(original["content_sha256"], changed["content_sha256"])

    def test_cli_runs_the_supervised_worker_and_enforces_a_hard_deadline(self):
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "evidence.zip"
            output = Path(directory) / "result.json"
            bundle.write_bytes(evidence_zip(build_evidence(self.baseline_run)))
            command = [sys.executable, str(HERE / "reproduce_evidence.py"), str(bundle), "--output", str(output)]
            good = subprocess.run(command + ["--timeout", "30"], capture_output=True, text=True, timeout=40)
            self.assertEqual(good.returncode, 0, good.stderr + good.stdout)
            self.assertIn(json.loads(output.read_text())["status"], {"match", "environment_diff"})
            timed_out = subprocess.run(command + ["--timeout", "0.001"], capture_output=True, text=True, timeout=10)
            self.assertEqual(timed_out.returncode, 124, timed_out.stderr + timed_out.stdout)
            result = json.loads(output.read_text())
            self.assertEqual(result["status"], "timed_out")
            self.assertIsNone(result["semantic_match"])


if __name__ == "__main__":
    unittest.main()
