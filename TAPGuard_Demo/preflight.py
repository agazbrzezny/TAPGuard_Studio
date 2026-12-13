"""Offline rehearsal checks for the actual presentation computer.

This validates the local Python environment and both supplied workflows. It
does not claim to inspect a browser, projector, network disconnection or audio.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from adapter import ROOT, read_preset
from evidence import build_evidence
from experiment import accept_variant_result, added_prerequisites, make_variant
from experiment_evidence import build_experiment_evidence
from jobs import cancel_job, dispose_job, start_job, wait_job
from provenance import core_fingerprint
from version import STUDIO_VERSION


def check_environment() -> dict:
    dependencies = {}
    for name, expected in (("streamlit", "1.67.0"), ("graphviz", "0.21")):
        try:
            actual = version(name)
        except PackageNotFoundError:
            actual = None
        dependencies[name] = {"installed": actual, "expected": expected, "matches": actual == expected}
    core = core_fingerprint(ROOT)
    return {
        "python": platform.python_version(), "python_supported": sys.version_info[:2] == (3, 12),
        "platform": {"system": platform.system(), "machine": platform.machine()},
        "dependencies": dependencies,
        "core_manifest": {key: core[key] for key in ("manifest_check", "tracked_files", "manifest_sha256", "content_sha256")},
        "passed": sys.version_info[:2] == (3, 12)
                  and all(item["matches"] for item in dependencies.values())
                  and core["manifest_check"] == "verified",
    }


def run_preflight(timeout: float) -> dict:
    report = {"studio_version": STUDIO_VERSION, "created_at_utc": datetime.now(timezone.utc).isoformat(),
              "environment": check_environment(), "checks": [], "passed": False,
              "scope": "Local environment and real model analyses. Browser, projection, audio and offline-launch rehearsal remain manual checks."}
    if not report["environment"]["passed"]:
        report["error"] = "Environment check failed. Review the dependency and manifest details."
        return report

    def run(label: str, operation: str, payload: dict):
        print(f"Checking {label}...", flush=True)
        job = start_job(operation, payload, timeout_s=timeout)
        try:
            snapshot = wait_job(job)
        except KeyboardInterrupt:
            cancel_job(job)
            raise
        finally:
            dispose_job(job)
        record = {"label": label, "operation": operation, "state": snapshot["state"],
                  "elapsed_seconds": round(snapshot["elapsed_s"], 3)}
        report["checks"].append(record)
        if snapshot["state"] != "completed":
            record["error"] = snapshot.get("error", "No completed result")
            raise RuntimeError(f"{label}: {snapshot['state']}")
        print(f"  completed in {snapshot['elapsed_s']:.2f} s", flush=True)
        return snapshot["result"]

    try:
        hermes = run("Hermes verification", "verify_tour", {"source": read_preset("Hermes · shared route (unsafe)")})
        baseline = hermes["baseline_run"]
        if baseline["result"].violation is None or baseline["result"].violation.kind != "untrusted_provenance":
            raise RuntimeError("Hermes returned an unexpected reference outcome")
        if hermes["nominal_run"]["result"].violation is not None:
            raise RuntimeError("The Hermes listed order returned an unexpected violation")
        game = run("Hermes coalition", "game", {"run": baseline, "coalition": ["session-B"], "idle": "halt"})
        if not game["forceable"]:
            raise RuntimeError("The Hermes session-B reference coalition is not winning")
        candidates = run("Hermes one-edge repair", "one_edge_repairs", {"run": baseline})
        edge = ("bind_B", "bind_A")
        if edge not in [tuple(item) for item in candidates["repairs"]]:
            raise RuntimeError("The Hermes reference repair was not returned")
        after = run("Hermes repair recheck", "recheck", {"run": baseline, "edges": [edge], "method": "single-edge"})
        evidence = build_evidence(baseline, after=after, game=game)
        replay = run("Hermes evidence reproduction", "reproduce_evidence", {"report": evidence})
        if replay["status"] != "match":
            raise RuntimeError(f"Hermes reproduction returned {replay['status']}")
        variant = make_variant(baseline, after, edge)
        checked = run("Hermes experimental variant", "verify", {"source": variant["source"]})
        accept_variant_result(variant, checked)
        if checked["result"].violation is None or checked["result"].violation.kind != "untrusted_provenance":
            raise RuntimeError("The Hermes removed-edge variant returned an unexpected outcome")
        experiment_report = build_experiment_evidence(baseline, after, variant)
        replay = run("Hermes experiment reproduction", "reproduce_evidence", {"report": experiment_report})
        if replay["status"] != "match":
            raise RuntimeError(f"Hermes experiment reproduction returned {replay['status']}")

        baseline = run("E7b verification", "verify", {"source": read_preset("Guided repair · E7b workflow 7")})
        schedule = run("E7b schedule", "schedule", {"run": baseline})
        monitor = run("E7b monitor", "monitor", {"run": baseline})
        candidate = run("E7b guided repair", "guided_repair", {"run": baseline, "max_edges": 12})
        if not candidate.get("found") or not candidate.get("verified_safe_and_goal_preserving"):
            raise RuntimeError("E7b did not return an accepted repair candidate")
        after = run("E7b independent recheck", "recheck", {"run": baseline, "edges": candidate["edges"], "method": "guided"})
        comparison = run("E7b before-and-after comparison", "comparison",
                         {"run": baseline, "after": after, "include_monitor": True, "include_schedule": True})
        evidence = build_evidence(baseline, after=after, scheduler=schedule, monitor=monitor,
                                  guided=candidate, comparison=comparison)
        replay = run("E7b evidence reproduction", "reproduce_evidence", {"report": evidence})
        if replay["status"] != "match":
            raise RuntimeError(f"E7b reproduction returned {replay['status']}")
        variant = make_variant(baseline, after, added_prerequisites(baseline, after)[0])
        checked = run("E7b experimental variant", "verify", {"source": variant["source"]})
        accept_variant_result(variant, checked)
        experiment_report = build_experiment_evidence(baseline, after, variant)
        replay = run("E7b experiment reproduction", "reproduce_evidence", {"report": experiment_report})
        if replay["status"] != "match":
            raise RuntimeError(f"E7b experiment reproduction returned {replay['status']}")
        report["passed"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=30, help="Wall-time limit in seconds for each analysis (default: 30).")
    parser.add_argument("--output", type=Path, help="Write a JSON rehearsal report.")
    args = parser.parse_args(argv)
    if not 0 < args.timeout <= 300:
        parser.error("--timeout must be greater than zero and at most 300 seconds")
    started = time.monotonic()
    try:
        report = run_preflight(args.timeout)
    except KeyboardInterrupt:
        print("Preflight cancelled; the current analysis was stopped.", file=sys.stderr)
        return 130
    report["total_elapsed_seconds"] = round(time.monotonic() - started, 3)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    print("PREFLIGHT PASSED" if report["passed"] else "PREFLIGHT FAILED", flush=True)
    if report.get("error"):
        print(report["error"], file=sys.stderr)
    print("Also rehearse the browser, downloaded evidence and projector on the presentation computer.")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
