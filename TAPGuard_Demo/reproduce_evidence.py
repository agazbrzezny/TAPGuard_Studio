#!/usr/bin/env python3
"""Reproduce an evidence ZIP/report with a real supervised process deadline.

Example:
  python TAPGuard_Demo/reproduce_evidence.py tapguard_evidence.zip \
      --output reproduction.json --timeout 30

Exit codes: 0 match or semantic match with environment differences; 1 semantic
mismatch; 2 invalid input/execution error; 3 inconclusive; 124 timeout; 130 cancel.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from jobs import cancel_job, dispose_job, start_job, wait_job
from reproduction import load_evidence, result_exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reproduce recorded TAPGuard formal-model analyses.")
    parser.add_argument("evidence", type=Path, help="Evidence ZIP or report.json")
    parser.add_argument("--output", type=Path, help="Write the machine-readable reproduction result here")
    parser.add_argument("--timeout", type=float, default=30.0, help="Hard worker deadline in seconds (default: 30)")
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 3600:
        parser.error("--timeout must be finite and between 0 and 3600 seconds")
    if args.output is not None and args.output.resolve() == args.evidence.resolve():
        parser.error("--output must not overwrite the input evidence")
    job = None
    try:
        report = load_evidence(args.evidence)
        job = start_job("reproduce_evidence", {"report": report}, timeout_s=args.timeout)
        terminal = wait_job(job)
        if terminal["state"] == "completed":
            result = terminal["result"]
        elif terminal["state"] == "timed_out":
            result = {"status": "timed_out", "semantic_match": None,
                      "error": "The reproduction process exceeded its deadline; no completed reproduction verdict is available.",
                      "timeout_s": args.timeout, "elapsed_s": terminal.get("elapsed_s")}
        elif terminal["state"] == "cancelled":
            result = {"status": "cancelled", "semantic_match": None, "error": "Reproduction was cancelled."}
        else:
            result = {"status": "error", "semantic_match": None,
                      "error": terminal.get("error", "The reproduction process failed without a result.")}
    except KeyboardInterrupt:
        if job is not None:
            cancel_job(job)
        result = {"status": "cancelled", "semantic_match": None, "error": "Reproduction was interrupted."}
    except Exception as exc:
        result = {"status": "error", "semantic_match": None,
                  "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if job is not None:
            dispose_job(job)
    encoded = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if args.output is not None:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded, encoding="utf-8")
        except OSError as exc:
            print(f"Could not write reproduction result: {exc}", file=sys.stderr)
            return 2
        print(f"{result['status']}: {args.output}")
    else:
        print(encoded, end="")
    return result_exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
