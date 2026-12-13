"""Real subprocess tests, including killing a genuinely expensive R7 search."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapter import read_preset
from analysis_service import make_run
from jobs import (ALLOWED_OPERATIONS, cancel_job, dispose_job, poll_job, start_job,
                  wait_job)


def hard_model():
    # Independent record-free waits yield 2^24 completed-action subsets. This
    # is a valid R7 model, not an injected sleep or a test-only worker operation.
    return {"actions": [{"name": f"wait_{i}", "actor": "worker", "kind": "wait", "delay": 0}
                        for i in range(24)]}


def process_exists(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class AnalysisJobTests(unittest.TestCase):
    def setUp(self):
        self.jobs = []

    def tearDown(self):
        for job in self.jobs:
            dispose_job(job)

    def start(self, operation, payload, timeout_s=10):
        job = start_job(operation, payload, timeout_s)
        self.jobs.append(job)
        return job

    def worker_pid(self, job):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            path = job._directory / "worker.json"
            if path.exists():
                return json.loads(path.read_text())["pid"]
            time.sleep(0.01)
        self.fail("Real worker did not start")

    def test_successful_real_hermes_verification_is_pickled_back(self):
        job = self.start("verify", {"source": read_preset("Hermes · shared route (unsafe)")})
        snapshot = wait_job(job)
        self.assertEqual(snapshot["state"], "completed", snapshot.get("error"))
        self.assertEqual(snapshot["job_id"], job.job_id)
        result = snapshot["result"]["result"]
        self.assertEqual(result.violation.kind, "untrusted_provenance")
        self.assertEqual(result.explored_states, 13)
        self.assertEqual(poll_job(job)["state"], "completed")

    def test_verify_tour_preserves_distinct_modes(self):
        job = self.start("verify_tour", {"source": read_preset("Hermes · shared route (unsafe)")})
        snapshot = wait_job(job)
        self.assertEqual(snapshot["state"], "completed", snapshot.get("error"))
        self.assertEqual(snapshot["result"]["baseline_run"]["mode"], "exhaustive")
        self.assertEqual(snapshot["result"]["nominal_run"]["mode"], "nominal")

    def test_invalid_model_is_a_failed_job_not_a_safety_result(self):
        job = self.start("verify", {"source": '{"actions": []}'})
        snapshot = wait_job(job)
        self.assertEqual(snapshot["state"], "failed")
        self.assertNotIn("result", snapshot)
        self.assertTrue(snapshot["error"])

    def test_allowlisted_extra_operations_keep_provenance_and_real_results(self):
        run = make_run(read_preset("Hermes · shared route (unsafe)"))
        for operation, parameters, expected_field in (
            ("game", {"coalition": ["session-B"], "idle": "resume"}, "forceable"),
            ("minimal_coalitions", {"idle": "resume"}, "minimal_winning_coalitions"),
            ("schedule", {}, "groups"),
            ("monitor", {}, "abort_probability"),
            ("one_edge_repairs", {}, "repairs"),
            ("guided_repair", {"max_edges": 12}, "found"),
        ):
            with self.subTest(operation=operation):
                job = self.start(operation, {"run": run, **parameters})
                snapshot = wait_job(job)
                self.assertEqual(snapshot["state"], "completed", snapshot.get("error"))
                result = snapshot["result"]
                self.assertEqual(result["model_hash"], run["model_hash"])
                self.assertEqual(result["input_hash"], run["input_hash"])
                self.assertIn(expected_field, result)
                if operation in {"game", "minimal_coalitions"}:
                    self.assertEqual(result["idle"], "resume")

    def test_recheck_and_comparison_run_through_the_worker(self):
        run = make_run(read_preset("Hermes · shared route (unsafe)"))
        job = self.start("recheck", {"run": run, "edges": [("bind_B", "bind_A")], "method": "single-edge"})
        snapshot = wait_job(job)
        self.assertEqual(snapshot["state"], "completed", snapshot.get("error"))
        after = snapshot["result"]
        self.assertTrue(after["completion_verified"])
        comparison = self.start("comparison", {"run": run, "after": after,
                                                "include_monitor": True, "include_schedule": True})
        compared = wait_job(comparison)
        self.assertEqual(compared["state"], "completed", compared.get("error"))
        self.assertEqual(compared["result"]["model_hash"], after["model_hash"])
        self.assertEqual(compared["result"]["monitor"]["after"]["abort_probability"], 0.0)

    def test_two_hermes_models_remain_distinct(self):
        snapshot = wait_job(self.start("compare_hermes", {}))
        self.assertEqual(snapshot["state"], "completed", snapshot.get("error"))
        original, isolated = snapshot["result"]
        self.assertFalse(original["result"].safe_within_bound)
        self.assertTrue(isolated["result"].safe_within_bound)
        self.assertNotEqual(original["model_hash"], isolated["model_hash"])

    def test_cancel_terminates_a_real_running_search_and_never_accepts_late_output(self):
        job = self.start("verify", {"source": hard_model()}, timeout_s=10)
        pid = self.worker_pid(job)
        time.sleep(0.12)
        self.assertEqual(poll_job(job)["state"], "running")
        self.assertTrue(process_exists(pid))
        snapshot = cancel_job(job)
        self.assertEqual(snapshot["state"], "cancelled")
        self.assertFalse(process_exists(pid))
        time.sleep(0.08)
        self.assertEqual(poll_job(job)["state"], "cancelled")
        self.assertNotIn("result", poll_job(job))
        self.assertFalse((job._directory / "result.pkl").exists())

    def test_timeout_terminates_search_even_without_ui_polling(self):
        job = self.start("verify", {"source": hard_model()}, timeout_s=0.7)
        pid = self.worker_pid(job)
        # Deliberately no poll_job call until the budget has passed.
        time.sleep(1.15)
        self.assertFalse(process_exists(pid))
        snapshot = poll_job(job)
        self.assertEqual(snapshot["state"], "timed_out", snapshot)
        self.assertNotIn("result", snapshot)
        self.assertLess(snapshot["elapsed_s"], 1.3)

    def test_immediate_cancel_and_disposal_are_idempotent(self):
        job = self.start("verify", {"source": hard_model()}, timeout_s=10)
        directory = job._directory
        self.assertEqual(cancel_job(job)["state"], "cancelled")
        dispose_job(job)
        dispose_job(job)
        self.assertFalse(directory.exists())
        self.assertEqual(poll_job(job)["state"], "cancelled")
        self.assertNotIn("result", poll_job(job))

    def test_completed_result_survives_resource_disposal(self):
        job = self.start("verify", {"source": read_preset("Safe purchase")})
        self.assertEqual(wait_job(job)["state"], "completed")
        directory = job._directory
        dispose_job(job)
        self.assertFalse(directory.exists())
        snapshot = poll_job(job)
        self.assertEqual(snapshot["state"], "completed")
        self.assertTrue(snapshot["result"]["result"].safe_within_bound)

    @unittest.skipUnless(os.name == "posix", "Owner reparenting check is for macOS/Linux")
    def test_owner_exit_terminates_executor_and_removes_private_files(self):
        app_dir = str(Path(__file__).resolve().parents[1])
        code = (
            "import sys,os,time,json\n"
            f"sys.path.insert(0, {app_dir!r})\n"
            "from jobs import start_job\n"
            f"job=start_job('verify', {{'source': {hard_model()!r}}}, timeout_s=5)\n"
            "path=job._directory/'worker.json'\n"
            "deadline=time.monotonic()+3\n"
            "while not path.exists() and time.monotonic()<deadline: time.sleep(.01)\n"
            "worker=json.loads(path.read_text())\n"
            "print(json.dumps({'directory':str(job._directory),'pid':worker['pid']}),flush=True)\n"
            "os._exit(0)\n"  # Skip finalizers: the independent supervisor must clean up.
        )
        completed = subprocess.run([sys.executable, "-c", code], capture_output=True,
                                   text=True, timeout=5, check=True)
        info = json.loads(completed.stdout)
        directory = Path(info["directory"])
        deadline = time.monotonic() + 3
        while directory.exists() and time.monotonic() < deadline:
            time.sleep(0.025)
        self.assertFalse(directory.exists())
        self.assertFalse(process_exists(info["pid"]))

    def test_allowlist_and_time_budget_are_checked_before_start(self):
        self.assertNotIn("sleep", ALLOWED_OPERATIONS)
        with self.assertRaises(ValueError):
            start_job("arbitrary_callable", {})
        for budget in (0, -1, float("inf"), float("nan"), True):
            with self.assertRaises(ValueError):
                start_job("verify", {}, budget)


if __name__ == "__main__":
    unittest.main()
