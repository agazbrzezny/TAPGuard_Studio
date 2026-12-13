"""Explicit, reusable Studio operations over the unchanged TAPGuard R7 engine.

This module has no Streamlit dependency or mutable global/session state.  View
rendering should read the returned records rather than rerun these operations.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Iterable

from adapter import add_dependency, analysis_input_hash, parse_and_load, verify
from experimental_extensions import (all_runs_complete_summary, bsp_run,
                                     critical_path, random_monitor_probability)
from provenance import capture_runtime

ANALYSIS_MODES = ("exhaustive", "bounded", "nominal")


def model_hash(cfg: dict) -> str:
    """Hash the exact JSON model, independently of formatting and key order."""
    raw = json.dumps(cfg, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def make_run(source: str | bytes | dict, mode: str = "exhaustive",
             bound: int | None = None) -> dict[str, Any]:
    if mode not in ANALYSIS_MODES:
        raise ValueError(f"Unknown analysis mode: {mode!r}")
    if isinstance(source, dict):
        source = json.dumps(source, ensure_ascii=False, allow_nan=False)
    cfg, actions = parse_and_load(source)
    ttl = int(cfg.get("approval_ttl", 30))
    n = len(actions)
    effective_bound = n if bound is None else bound
    if type(effective_bound) is not int or not 1 <= effective_bound <= n:
        raise ValueError("Action bound must be an integer between 1 and the number of actions")
    if mode == "exhaustive" and effective_bound != n:
        raise ValueError("Exhaustive analysis requires the full action bound")
    nominal = mode == "nominal"
    runtime = capture_runtime()
    result = verify(actions, ttl, effective_bound, nominal=nominal)
    return {"cfg": cfg, "acts": actions, "ttl": ttl, "bound": effective_bound,
            "nominal": nominal, "result": result, "mode": mode,
            "model_hash": model_hash(cfg), "input_hash": analysis_input_hash(actions, ttl),
            "runtime": runtime,
            "operation": {"name": "verify", "parameters": {"mode": mode,
                "bound": effective_bound, "approval_ttl": ttl, "nominal": nominal},
                "parameters_status": "recorded"}}


def validate_run(run: dict) -> None:
    """Reject stale/mixed records without repeating model exploration."""
    required = {"cfg", "acts", "ttl", "bound", "nominal", "result", "mode",
                "model_hash", "input_hash"}
    if not isinstance(run, dict) or not required <= run.keys():
        raise ValueError("Analysis record is missing model provenance; run verification again")
    if run["model_hash"] != model_hash(run["cfg"]):
        raise ValueError("Analysis model hash does not match its JSON model")
    _, loaded_actions = parse_and_load(json.dumps(run["cfg"], ensure_ascii=False, allow_nan=False))
    ttl = int(run["cfg"].get("approval_ttl", 30))
    canonical_input = analysis_input_hash(loaded_actions, ttl)
    if (run["ttl"] != ttl or run["input_hash"] != canonical_input
            or analysis_input_hash(run["acts"], run["ttl"]) != canonical_input):
        raise ValueError("Analysis actions or policy do not match their model provenance")
    if run["mode"] not in ANALYSIS_MODES or run["nominal"] != (run["mode"] == "nominal"):
        raise ValueError("Analysis mode is inconsistent")
    if type(run["bound"]) is not int or not 1 <= run["bound"] <= len(run["acts"]):
        raise ValueError("Analysis bound is inconsistent")
    if run["mode"] == "exhaustive" and run["bound"] != len(run["acts"]):
        raise ValueError("Exhaustive analysis record has a shorter action bound")


def stamp_result(run: dict, payload: dict, *, operation: str | None = None,
                 parameters: dict | None = None, runtime: dict | None = None) -> dict:
    """Attach provenance at computation time; never relabel an old result."""
    validate_run(run)
    if not isinstance(payload, dict):
        raise TypeError("An analysis result must be a dictionary")
    for key in ("model_hash", "input_hash"):
        if key in payload and payload[key] != run[key]:
            raise ValueError(f"Result {key} belongs to a different model")
    stamped = copy.deepcopy(payload)
    stamped.update(model_hash=run["model_hash"], input_hash=run["input_hash"])
    # Preserve metadata captured by a worker.  When called immediately after a
    # direct operation, explicitly label that later capture point; export never
    # creates or refreshes this historical record.
    if runtime is not None:
        stamped["runtime"] = copy.deepcopy(runtime)
    elif "runtime" not in stamped:
        stamped["runtime"] = capture_runtime(capture_point="operation_result")
    if operation is not None:
        stamped["operation"] = {"name": operation, "parameters": copy.deepcopy(parameters),
                                "parameters_status": "recorded" if parameters is not None else "unavailable"}
    elif "operation" not in stamped:
        name, params = _operation_from_result(stamped)
        stamped["operation"] = {"name": name, "parameters": params,
                                "parameters_status": "recorded" if params is not None else "unavailable"}
    return stamped


def _operation_from_result(payload: dict) -> tuple[str, dict | None]:
    """Recover only options explicitly represented by a returned result."""
    if "forceable" in payload and "coalition" in payload:
        return "coalition_game", {"coalition": payload["coalition"], "idle": payload.get("idle"),
                                  "require_progress": payload.get("require_progress")}
    if "minimal_winning_coalitions" in payload:
        return "minimal_coalitions", {"idle": payload.get("idle"),
                                      "require_progress": payload.get("require_progress"), "max_size": None}
    if "abort_probability" in payload:
        return "monitor", {"scheduler": "uniform_enabled"}
    if "groups" in payload and "executed" in payload:
        return "scheduler", {"algorithm": "E3"}
    if "search_rounds" in payload or "repairable" in payload:
        return "guided_repair", None  # max_edges is not recoverable from a result
    return "unspecified", None


def _normalise_edges(edges: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    result = []
    for edge in edges:
        if (not isinstance(edge, (list, tuple)) or len(edge) != 2
                or not all(isinstance(name, str) for name in edge)):
            raise ValueError("Every repair edge must contain two action names")
        pair = tuple(edge)
        if pair not in result:
            result.append(pair)
    return result


def recheck_repair(run: dict, edges: Iterable[tuple[str, str]], *,
                   method: str = "single-edge") -> dict[str, Any]:
    validate_run(run)
    added_edges = _normalise_edges(edges)
    modified = copy.deepcopy(run["cfg"])
    for before, after in added_edges:
        modified = add_dependency(modified, before, after)
    checked = make_run(modified, mode="exhaustive")
    if not checked["result"].safe_within_bound or checked["result"].violation is not None:
        raise ValueError("Repair rejected: the modified model still has a reachable policy violation")
    complete = bool(all_runs_complete_summary(checked["acts"], checked["ttl"]))
    if not complete:
        raise ValueError("Repair rejected: not every maximal run completes all workflow actions")
    before_cost = critical_path(run["acts"])
    after_cost = critical_path(checked["acts"])
    checked.update(edges=added_edges, method=str(method),
                   base_model_hash=run["model_hash"], completion_verified=complete,
                   critical_path_before=before_cost, critical_path_after=after_cost,
                   relative_cost=((after_cost - before_cost) / before_cost if before_cost else 0.0))
    checked["operation"] = {"name": "recheck_repair", "parameters": {
        "edges": [list(edge) for edge in added_edges], "method": str(method),
        "mode": "exhaustive", "bound": len(checked["acts"]), "approval_ttl": checked["ttl"],
        "completion": "all_maximal_runs_complete_all_actions"}, "parameters_status": "recorded"}
    return checked


def validate_repair_link(run: dict, after: dict) -> None:
    validate_run(run)
    validate_run(after)
    if after.get("base_model_hash") != run["model_hash"]:
        raise ValueError("Repaired analysis belongs to a different original model")
    if (after["nominal"] or after["bound"] != len(after["acts"])
            or not after["result"].safe_within_bound
            or after["result"].violation is not None
            or after.get("completion_verified") is not True):
        raise ValueError("Repaired analysis lacks a full safety and completion recheck")
    modified = copy.deepcopy(run["cfg"])
    for before_name, after_name in _normalise_edges(after.get("edges", [])):
        modified = add_dependency(modified, before_name, after_name)
    if model_hash(modified) != after["model_hash"]:
        raise ValueError("Repair edges do not produce the recorded repaired model")


def repair_comparison(run: dict, after: dict, *, include_monitor: bool = False,
                      include_schedule: bool = False) -> dict[str, Any]:
    """Compute requested before/after extras once, following an explicit action."""
    validate_repair_link(run, after)
    runtime = capture_runtime()
    comparison = {"base_model_hash": run["model_hash"], "model_hash": after["model_hash"],
                  "monitor": None, "scheduler": None, "runtime": runtime,
                  "operation": {"name": "repair_comparison", "parameters": {
                      "include_monitor": bool(include_monitor), "include_schedule": bool(include_schedule)},
                      "parameters_status": "recorded"}}
    if include_monitor:
        if max(len(run["acts"]), len(after["acts"])) > 14:
            raise ValueError("Interactive monitor comparison is limited to 14 actions")
        comparison["monitor"] = {
            "before": stamp_result(run, random_monitor_probability(run["acts"], run["ttl"]),
                                   operation="monitor", parameters={"scheduler": "uniform_enabled"}, runtime=runtime),
            "after": stamp_result(after, random_monitor_probability(after["acts"], after["ttl"]),
                                  operation="monitor", parameters={"scheduler": "uniform_enabled"}, runtime=runtime)}
    if include_schedule:
        comparison["scheduler"] = {
            "before": stamp_result(run, bsp_run(run["acts"], run["ttl"]),
                                   operation="scheduler", parameters={"algorithm": "E3"}, runtime=runtime),
            "after": stamp_result(after, bsp_run(after["acts"], after["ttl"]),
                                  operation="scheduler", parameters={"algorithm": "E3"}, runtime=runtime)}
    return comparison
