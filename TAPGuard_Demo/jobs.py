"""Cancellable, wall-time-bounded subprocess operations for Studio.

Only the fixed operations below can be started. Pickle is private internal IPC:
this module NEVER reads an uploaded pickle or an externally supplied job path.
The supervisor enforces the deadline even when the UI stops polling. Results
are accepted once and are never accepted after cancellation.
"""
from __future__ import annotations

import atexit
import json
import math
import os
import pickle
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


ALLOWED_OPERATIONS = frozenset({
    "verify", "verify_tour", "compare_hermes", "one_edge_repairs", "game",
    "minimal_coalitions", "guided_repair", "recheck", "comparison", "schedule",
    "monitor", "reproduce_evidence",
})
TERMINAL_STATES = frozenset({"completed", "failed", "cancelled", "timed_out"})
_LIVE_JOBS: weakref.WeakValueDictionary = weakref.WeakValueDictionary()
_REGISTRY_LOCK = threading.RLock()


@dataclass(frozen=True, eq=False)
class Job:
    job_id: str
    operation: str
    timeout_s: float
    _directory: Path = field(repr=False)
    _process: subprocess.Popen = field(repr=False)
    _started: float = field(repr=False)
    _cache: dict = field(default_factory=dict, repr=False)
    _lock: Any = field(default_factory=threading.RLock, repr=False)


def _atomic_bytes(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            os.chmod(temporary, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_json(path: Path, data: dict) -> None:
    _atomic_bytes(path, json.dumps(data, allow_nan=False).encode("utf-8"))


def _read_json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _terminate_worker_group(pid: int) -> None:
    """Last-resort cleanup of a worker group created by our supervisor."""
    if type(pid) is not int or pid <= 1 or pid == os.getpid():
        return
    try:
        if os.name == "posix":
            # Every executor starts a new session, so its pid is its pgid.
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _stop_resources(process: subprocess.Popen, directory: Path, job_id: str) -> None:
    """Request graceful supervisor cleanup, then enforce termination if needed."""
    if process.poll() is None:
        try:
            _atomic_json(directory / "cancel.request", {"job_id": job_id})
        except OSError:
            pass
        try:
            process.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            worker = _read_json(directory / "worker.json") or {}
            if worker.get("job_id") == job_id:
                _terminate_worker_group(worker.get("pid"))
            process.terminate()
            try:
                process.wait(timeout=0.3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
    # A supervisor killed unexpectedly can leave its executor behind. A
    # normal terminal status is written only after that executor was reaped.
    terminal = _read_json(directory / "status.json")
    if terminal is None:
        worker = _read_json(directory / "worker.json") or {}
        if worker.get("job_id") == job_id:
            _terminate_worker_group(worker.get("pid"))


def _finalize_resources(process, directory: Path, job_id: str) -> None:
    try:
        _stop_resources(process, directory, job_id)
    except Exception:
        pass
    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def start_job(operation: str, payload: dict, timeout_s: float = 30) -> Job:
    """Start one allowlisted operation; the budget includes process startup."""
    if operation not in ALLOWED_OPERATIONS:
        raise ValueError(f"Unknown analysis operation: {operation!r}")
    if not isinstance(payload, dict):
        raise TypeError("Job payload must be an internal dictionary")
    if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s) or timeout_s <= 0):
        raise ValueError("Analysis time budget must be a positive finite number")
    directory = Path(tempfile.mkdtemp(prefix="tapguard_job_"))
    os.chmod(directory, 0o700)
    job_id = uuid.uuid4().hex
    started = time.monotonic()
    try:
        _atomic_bytes(directory / "input.pkl", pickle.dumps(
            {"job_id": job_id, "operation": operation, "payload": payload},
            protocol=pickle.HIGHEST_PROTOCOL))
        _atomic_json(directory / "control.json", {
            "job_id": job_id, "operation": operation, "owner_pid": os.getpid(),
            "started": started, "timeout_s": float(timeout_s),
            "deadline": started + float(timeout_s),
        })
        worker_script = Path(__file__).with_name("job_worker.py").resolve()
        process = subprocess.Popen(
            [sys.executable, str(worker_script), "--supervise", str(directory)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=str(worker_script.parent), start_new_session=(os.name == "posix"),
        )
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    job = Job(job_id, operation, float(timeout_s), directory, process, started)
    job._cache["finalizer"] = weakref.finalize(job, _finalize_resources, process, directory, job_id)
    with _REGISTRY_LOCK:
        _LIVE_JOBS[job_id] = job
    return job


def _snapshot(job: Job, state: str, *, elapsed: float | None = None,
              result: Any = None, error: str | None = None) -> dict:
    snapshot = {"job_id": job.job_id, "operation": job.operation, "state": state,
                "elapsed_s": max(0.0, time.monotonic() - job._started if elapsed is None else elapsed)}
    if state == "completed":
        snapshot["result"] = result
    if error:
        snapshot["error"] = error
    return snapshot


def _cache_terminal(job: Job, snapshot: dict) -> dict:
    job._cache["terminal"] = snapshot
    return dict(snapshot)


def poll_job(job: Job) -> dict:
    """Return running or a stable terminal snapshot. Never rerun an analysis."""
    if not isinstance(job, Job):
        raise TypeError("Expected the Job returned by start_job")
    with job._lock:
        if "terminal" in job._cache:
            return dict(job._cache["terminal"])
        if job._cache.get("cancel_requested"):
            return _cache_terminal(job, _snapshot(job, "cancelled", error="Analysis cancelled."))
        status = _read_json(job._directory / "status.json")
        if status is not None:
            if (status.get("job_id") != job.job_id or status.get("operation") != job.operation
                    or status.get("state") not in TERMINAL_STATES):
                _stop_resources(job._process, job._directory, job.job_id)
                return _cache_terminal(job, _snapshot(job, "failed", error="Analysis returned an invalid job identity."))
            state = status["state"]
            result = None
            if state == "completed":
                try:
                    # Register the canonical dataclass module paths before
                    # reading a result produced by our own trusted executor.
                    import adapter  # noqa: F401
                    with (job._directory / "result.pkl").open("rb") as stream:
                        envelope = pickle.load(stream)
                    if envelope.get("job_id") != job.job_id or envelope.get("operation") != job.operation:
                        raise ValueError("Result belongs to a different job")
                    result = envelope["result"]
                except Exception as exc:
                    state = "failed"
                    status["error"] = f"Could not read the internal analysis result: {type(exc).__name__}: {exc}"
            job._process.poll()  # Reap a finished supervisor without blocking UI.
            return _cache_terminal(job, _snapshot(job, state, elapsed=status.get("elapsed_s"),
                                                  result=result, error=status.get("error")))
        if job._process.poll() is not None:
            _stop_resources(job._process, job._directory, job.job_id)
            return _cache_terminal(job, _snapshot(job, "failed", error="The analysis supervisor stopped without a result."))
        return _snapshot(job, "running")


def cancel_job(job: Job) -> dict:
    """Cancel a running operation and terminate it before returning.

    A cancellation that wins while the job is running latches locally before
    signalling the supervisor. A racing or late output cannot become a result.
    Already terminal jobs keep their terminal state.
    """
    with job._lock:
        current = poll_job(job)
        if current["state"] != "running":
            return current
        job._cache["cancel_requested"] = True
        _stop_resources(job._process, job._directory, job.job_id)
        for name in ("result.pkl", "worker-result.pkl"):
            (job._directory / name).unlink(missing_ok=True)
        return _cache_terminal(job, _snapshot(job, "cancelled", error="Analysis cancelled; no result was accepted."))


def dispose_job(job: Job) -> None:
    """Idempotently stop an active job and remove its private IPC directory.

    Its final snapshot remains available through poll_job after disposal.
    """
    with job._lock:
        if job._cache.get("disposed"):
            return
        cancel_job(job)
        _stop_resources(job._process, job._directory, job.job_id)
        shutil.rmtree(job._directory, ignore_errors=True)
        job._cache["disposed"] = True
        finalizer = job._cache.pop("finalizer", None)
        if finalizer is not None:
            finalizer.detach()
        with _REGISTRY_LOCK:
            _LIVE_JOBS.pop(job.job_id, None)


def wait_job(job: Job, poll_interval: float = 0.05) -> dict:
    """Blocking convenience for CLI/tests; the independent deadline still applies."""
    interval = max(0.01, min(float(poll_interval), 0.5))
    while True:
        snapshot = poll_job(job)
        if snapshot["state"] != "running":
            return snapshot
        time.sleep(interval)


def _cleanup_at_exit() -> None:
    with _REGISTRY_LOCK:
        jobs = list(_LIVE_JOBS.values())
    for job in jobs:
        try:
            dispose_job(job)
        except Exception:
            pass


atexit.register(_cleanup_at_exit)
