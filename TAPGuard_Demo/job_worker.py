"""Internal supervisor/executor entry point. Not an external model-file CLI.

The supervisor owns wall-clock cancellation and runs separately from both the
UI and the solver. The solver has its own process group so termination also
stops descendants on macOS/Linux. Uploaded content is never unpickled here:
input.pkl is written only by jobs.start_job into a newly private directory.
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from jobs import ALLOWED_OPERATIONS, _atomic_bytes, _atomic_json, _read_json


def _dispatch(operation: str, payload: dict):
    from adapter import (find_goal_preserving_repairs, read_preset, run_game,
                         run_minimal_coalitions)
    from analysis_service import (make_run, recheck_repair, repair_comparison,
                                  stamp_result, validate_run)
    from experimental_extensions import bsp_run, guided_repair, random_monitor_probability

    if operation == "verify":
        return make_run(payload["source"], mode=payload.get("mode", "exhaustive"), bound=payload.get("bound"))
    if operation == "verify_tour":
        return {"baseline_run": make_run(payload["source"], mode="exhaustive"),
                "nominal_run": make_run(payload["source"], mode="nominal")}
    if operation == "compare_hermes":
        return (make_run(read_preset("Hermes · shared route (unsafe)")),
                make_run(read_preset("Hermes · isolated routes (repaired)")))
    if operation == "reproduce_evidence":
        from reproduction import reproduce_report
        return reproduce_report(payload["report"])

    run = payload["run"]
    validate_run(run)
    if operation == "recheck":
        return recheck_repair(run, payload["edges"], method=payload.get("method", "single-edge"))
    if operation == "comparison":
        return repair_comparison(run, payload["after"], include_monitor=bool(payload.get("include_monitor", False)),
                                 include_schedule=bool(payload.get("include_schedule", False)))

    from provenance import capture_runtime
    runtime = capture_runtime()
    acts, ttl = run["acts"], run["ttl"]
    if operation == "one_edge_repairs":
        result = {"repairs": list(find_goal_preserving_repairs(acts, ttl))}
        metadata_op, parameters = "single_edge_search", {}
    elif operation == "game":
        coalition, idle = list(payload.get("coalition", [])), payload.get("idle", "halt")
        result = run_game(acts, ttl, coalition, idle=idle)
        metadata_op, parameters = "coalition_game", {"coalition": coalition, "idle": idle, "require_progress": True}
    elif operation == "minimal_coalitions":
        idle = payload.get("idle", "halt")
        result = run_minimal_coalitions(acts, ttl, idle=idle)
        metadata_op, parameters = "minimal_coalitions", {"idle": idle, "require_progress": True}
    elif operation == "guided_repair":
        max_edges = payload.get("max_edges", 12)
        if type(max_edges) is not int or max_edges < 1:
            raise ValueError("Guided repair edge budget must be a positive integer")
        result = guided_repair(acts, ttl, max_edges=max_edges)
        metadata_op, parameters = "guided_repair", {"max_edges": max_edges}
    elif operation == "schedule":
        result = bsp_run(acts, ttl)
        metadata_op, parameters = "scheduler", {"algorithm": "E3"}
    elif operation == "monitor":
        if len(acts) > 14:
            raise ValueError("Interactive monitor probability is limited to 14 actions")
        result = random_monitor_probability(acts, ttl)
        metadata_op, parameters = "monitor", {"scheduler": "uniform_enabled"}
    else:
        raise ValueError(f"Unsupported internal operation: {operation!r}")
    return stamp_result(run, result, operation=metadata_op, parameters=parameters, runtime=runtime)


def _validate_directory(directory: Path) -> dict:
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
        raise ValueError("Internal job directory is invalid")
    if os.name == "posix" and (directory.stat().st_mode & 0o077):
        raise ValueError("Internal job directory must be private")
    control = _read_json(directory / "control.json")
    if not control or control.get("operation") not in ALLOWED_OPERATIONS:
        raise ValueError("Internal operation is invalid")
    return control


def _execute(directory: Path, control: dict) -> int:
    try:
        import adapter  # noqa: F401 - canonical dataclass paths for private IPC
        with (directory / "input.pkl").open("rb") as stream:
            envelope = pickle.load(stream)
        if (envelope.get("job_id") != control["job_id"]
                or envelope.get("operation") != control["operation"]):
            raise ValueError("Internal job input has a mismatched identity")
        result = _dispatch(control["operation"], envelope["payload"])
        _atomic_bytes(directory / "worker-result.pkl", pickle.dumps(
            {"job_id": control["job_id"], "operation": control["operation"], "result": result},
            protocol=pickle.HIGHEST_PROTOCOL))
        _atomic_json(directory / "worker-status.json", {
            "job_id": control["job_id"], "state": "completed", "finished": time.monotonic()})
        return 0
    except Exception as exc:
        _atomic_json(directory / "worker-status.json", {
            "job_id": control["job_id"], "state": "failed", "finished": time.monotonic(),
            "error": f"{type(exc).__name__}: {exc}"[:4000]})
        return 1


def _stop_executor(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=0.15)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        process.wait(timeout=1)


def _supervise(directory: Path, control: dict) -> int:
    process = None
    state, error = "failed", "Analysis did not produce a result."
    owner_lost = False
    try:
        if (directory / "cancel.request").exists():
            state, error = "cancelled", "Analysis cancelled before the executor started."
        elif time.monotonic() >= control["deadline"]:
            state, error = "timed_out", "Analysis exceeded its wall-time budget during startup."
        else:
            process = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--execute", str(directory)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                cwd=str(Path(__file__).resolve().parent), start_new_session=(os.name == "posix"),
            )
            _atomic_json(directory / "worker.json", {
                "job_id": control["job_id"], "pid": process.pid, "supervisor_pid": os.getpid()})
            while True:
                if (directory / "cancel.request").exists():
                    state, error = "cancelled", "Analysis cancelled; executor terminated."
                    break
                if os.getppid() != control["owner_pid"]:
                    state, error, owner_lost = "cancelled", "The owning application closed.", True
                    break
                if time.monotonic() >= control["deadline"]:
                    state, error = "timed_out", f"Analysis exceeded its {control['timeout_s']:g}-second wall-time budget."
                    break
                if process.poll() is not None:
                    worker_status = _read_json(directory / "worker-status.json") or {}
                    if worker_status.get("job_id") != control["job_id"]:
                        state, error = "failed", f"Analysis executor exited without a valid result (exit {process.returncode})."
                    else:
                        state = worker_status.get("state", "failed")
                        error = worker_status.get("error")
                        if state == "completed" and process.returncode != 0:
                            state, error = "failed", f"Analysis executor failed after writing output (exit {process.returncode})."
                    break
                time.sleep(min(0.025, max(0.001, control["deadline"] - time.monotonic())))
    except Exception as exc:
        state, error = "failed", f"Analysis supervisor error: {type(exc).__name__}: {exc}"
    finally:
        if process is not None:
            _stop_executor(process)
    # Cancellation has priority over any output not yet published.
    if (directory / "cancel.request").exists():
        state, error = "cancelled", "Analysis cancelled; no result was accepted."
    if state == "completed":
        try:
            os.replace(directory / "worker-result.pkl", directory / "result.pkl")
        except OSError as exc:
            state, error = "failed", f"Could not publish analysis result: {exc}"
    if state != "completed":
        for name in ("worker-result.pkl", "result.pkl"):
            (directory / name).unlink(missing_ok=True)
    _atomic_json(directory / "status.json", {
        "job_id": control["job_id"], "operation": control["operation"], "state": state,
        "elapsed_s": max(0.0, time.monotonic() - control["started"]), "error": error,
    })
    if owner_lost:
        shutil.rmtree(directory, ignore_errors=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Internal TAPGuard analysis process")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--supervise", action="store_true")
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    control = _validate_directory(args.directory)
    return _supervise(args.directory, control) if args.supervise else _execute(args.directory, control)


if __name__ == "__main__":
    raise SystemExit(main())
