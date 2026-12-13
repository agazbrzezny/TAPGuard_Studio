"""Safely read evidence and reproduce recorded formal-model analyses.

No archive member is extracted or executed.  All computation uses the locally
installed, fingerprinted TAPGuard code.  Call reproduce_report in a supervised
job when a wall-clock deadline is required.
"""
from __future__ import annotations

import copy
import io
import json
import math
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, is_zipfile

from adapter import (add_dependency, analysis_input_hash, parse_and_load,
                     run_game, run_minimal_coalitions)
from analysis_service import make_run, model_hash, recheck_repair, repair_comparison
from experimental_extensions import bsp_run, guided_repair, random_monitor_probability
from experiment_evidence import EXPERIMENT_SCOPE, validate_experiment_report
from provenance import capture_runtime, compare_runtime, export_runtime, validate_runtime
from version import SUPPORTED_EVIDENCE_SCHEMAS
from tapguard.actions import apply
from tapguard.model import State
from tapguard.properties import check_state

MAX_INPUT_BYTES = 25 * 1024 * 1024
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 24 * 1024 * 1024
ALLOWED_MEMBERS = {"original.json", "repaired.json", "variant.json", "report.json", "summary.txt", "summary.html"}
SUPPORTED_SCHEMAS = SUPPORTED_EVIDENCE_SCHEMAS


class EvidenceValidationError(ValueError):
    pass


def _require(condition, message: str) -> None:
    if not condition:
        raise EvidenceValidationError(message)


def _json(raw: bytes, label: str) -> dict:
    _require(len(raw) <= MAX_MEMBER_BYTES, f"{label} exceeds the 8 MiB content limit")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise EvidenceValidationError(f"{label} contains a duplicate JSON key: {key}")
            result[key] = value
        return result
    def bad_number(value):
        raise EvidenceValidationError(f"{label} contains a non-finite JSON number: {value}")
    try:
        result = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=pairs, parse_constant=bad_number)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise EvidenceValidationError(f"Invalid {label}: {exc}") from exc
    _require(isinstance(result, dict), f"{label} must contain a JSON object")
    count = 0
    pending = [(result, 0)]
    while pending:
        value, depth = pending.pop()
        count += 1
        _require(depth <= 80 and count <= 200_000, f"{label} is too deeply nested or complex")
        if isinstance(value, dict):
            pending.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value)
    return result


def load_evidence(source: str | Path | bytes | bytearray) -> dict:
    """Read report JSON or a standard/experimental evidence ZIP, without extraction."""
    if isinstance(source, (bytes, bytearray)):
        raw = bytes(source)
    else:
        path = Path(source)
        _require(path.is_file(), "Evidence input is not a readable file")
        _require(path.stat().st_size <= MAX_INPUT_BYTES, "Evidence input exceeds the 25 MiB limit")
        with path.open("rb") as handle:
            raw = handle.read(MAX_INPUT_BYTES + 1)
    _require(len(raw) <= MAX_INPUT_BYTES, "Evidence input exceeds the 25 MiB limit")
    members = None
    if is_zipfile(io.BytesIO(raw)):
        members = {}
        try:
            with ZipFile(io.BytesIO(raw)) as archive:
                infos = archive.infolist()
                _require(1 <= len(infos) <= len(ALLOWED_MEMBERS), "Evidence ZIP has an unexpected number of members")
                total = 0
                for info in infos:
                    name = info.filename
                    path = PurePosixPath(name)
                    _require(name in ALLOWED_MEMBERS and not path.is_absolute()
                             and "\\" not in name and len(path.parts) == 1,
                             f"Unexpected or unsafe ZIP path: {name}")
                    _require(name not in members, f"Duplicate ZIP member: {name}")
                    _require(not info.is_dir() and not stat.S_ISLNK(info.external_attr >> 16),
                             f"ZIP member is not a regular data file: {name}")
                    _require(not (info.flag_bits & 1), "Encrypted evidence ZIPs are not supported")
                    _require(info.compress_type in {ZIP_STORED, ZIP_DEFLATED}, "Unsupported ZIP compression")
                    _require(info.file_size <= MAX_MEMBER_BYTES, f"ZIP member exceeds the 8 MiB limit: {name}")
                    total += info.file_size
                    _require(total <= MAX_TOTAL_BYTES, "ZIP expanded contents exceed the 24 MiB limit")
                    with archive.open(info) as member:
                        content = member.read(MAX_MEMBER_BYTES + 1)
                    _require(len(content) <= MAX_MEMBER_BYTES, f"Expanded ZIP member is too large: {name}")
                    members[name] = content
        except (BadZipFile, RuntimeError, OSError) as exc:
            raise EvidenceValidationError(f"Invalid evidence ZIP: {exc}") from exc
        _require({"report.json", "original.json"} <= members.keys(), "Evidence ZIP needs report.json and original.json")
        report = _json(members["report.json"], "report.json")
    else:
        report = _json(raw, "report JSON")
    validate_report(report)
    if members is not None:
        original = _json(members["original.json"], "original.json")
        _require(model_hash(original) == report["original"]["model_hash"], "original.json does not match the report's model hash")
        if report.get("artifact_kind") == "experiment":
            _require("variant.json" in members, "The experimental variant is missing from the ZIP")
            variant = _json(members["variant.json"], "variant.json")
            _require(model_hash(variant) == report["original"]["model_hash"],
                     "variant.json does not match the report's experimental model hash")
        else:
            _require("variant.json" not in members, "ZIP has an unreported experimental variant")
        repaired = report.get("repaired")
        if repaired is not None:
            _require("repaired.json" in members, "The repaired model is missing from the ZIP")
            cfg = _json(members["repaired.json"], "repaired.json")
            _require(model_hash(cfg) == repaired["model_hash"], "repaired.json does not match the report's model hash")
        else:
            _require("repaired.json" not in members, "ZIP has an unreported repaired model")
    return report


def _model_record(record: Any, label: str) -> tuple[dict, list, int]:
    _require(isinstance(record, dict), f"{label} model record is missing")
    cfg = record.get("model")
    _require(isinstance(cfg, dict), f"{label} model must be an object")
    digest = record.get("model_hash")
    _require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest), f"{label} model hash is invalid")
    _require(model_hash(cfg) == digest, f"{label} model hash mismatch")
    try:
        _, actions = parse_and_load(json.dumps(cfg, ensure_ascii=False, allow_nan=False))
    except (ValueError, TypeError) as exc:
        raise EvidenceValidationError(f"{label} model is invalid: {exc}") from exc
    ttl = cfg.get("approval_ttl", 30)
    _require(record.get("input_hash") == analysis_input_hash(actions, ttl), f"{label} engine input hash mismatch")
    analysis = record.get("analysis")
    _require(isinstance(analysis, dict), f"{label} analysis is missing")
    mode, bound = analysis.get("mode"), analysis.get("bound")
    _require(mode in {"exhaustive", "bounded", "nominal"}, f"{label} analysis mode is invalid")
    _require(type(bound) is int and 1 <= bound <= len(actions), f"{label} action bound is invalid")
    _require(mode != "exhaustive" or bound == len(actions), f"{label} exhaustive analysis has a shorter bound")
    _require(analysis.get("approval_ttl") == ttl, f"{label} recorded policy differs from the model")
    _require(analysis.get("action_count") == len(actions), f"{label} action count differs from the model")
    _require(analysis.get("backend") == ("execute_nominal" if mode == "nominal" else "explore"),
             f"{label} backend is inconsistent with the analysis mode")
    full = mode != "nominal" and bound == len(actions)
    _require(analysis.get("full_finite_model_check") is full, f"{label} analysis scope is inconsistent")
    _require(analysis.get("complete_action_bound") is (bound == len(actions)), f"{label} complete-bound flag is inconsistent")
    _require(type(analysis.get("safe_within_bound")) is bool, f"{label} safety result must be Boolean")
    violation = analysis.get("violation")
    _require(violation is None or (isinstance(violation, dict) and isinstance(violation.get("kind"), str)
                                  and isinstance(violation.get("trace"), list)), f"{label} violation data is invalid")
    _require(analysis["safe_within_bound"] is (violation is None), f"{label} verdict and violation contradict each other")
    expected_verdict = ("violation_found" if violation is not None else
                        "no_reachable_violation" if full else "no_violation_in_limited_check")
    _require(analysis.get("verdict") == expected_verdict, f"{label} semantic verdict label is inconsistent")
    validate_runtime(record.get("runtime"))
    op = record.get("operation")
    _require(op is None or isinstance(op, dict), f"{label} operation metadata is invalid")
    if op and op.get("parameters") is not None:
        params = op["parameters"]
        _require(isinstance(params, dict), f"{label} operation parameters are invalid")
        for key, expected in (("mode", mode), ("bound", bound), ("approval_ttl", ttl)):
            if key in params:
                _require(params[key] == expected, f"{label} operation parameter {key} is inconsistent")
    return cfg, actions, ttl


def _payload_provenance(payload: Any, record: dict, label: str) -> None:
    _require(isinstance(payload, dict), f"{label} must be an object")
    keys = [key for key in ("model_hash", "input_hash") if key in payload]
    _require(bool(keys), f"{label} has no model provenance")
    for key in keys:
        _require(payload[key] == record[key], f"{label} {key} mismatch")
    validate_runtime(payload.get("runtime"))
    op = payload.get("operation")
    _require(op is None or isinstance(op, dict), f"{label} operation metadata is invalid")
    if op is not None:
        _require(op.get("parameters") is None or isinstance(op["parameters"], dict),
                 f"{label} operation parameters are invalid")


def _optional_provenance(payload: Any, original: dict, repaired: dict | None, label: str) -> None:
    if payload is None:
        return
    if isinstance(payload, dict) and {"before", "after"} <= payload.keys():
        _require(repaired is not None, f"{label} comparison has no repaired model")
        _payload_provenance(payload["before"], original, f"{label} before")
        _payload_provenance(payload["after"], repaired, f"{label} after")
    else:
        _payload_provenance(payload, original, label)


def validate_report(report: dict) -> None:
    """Validate data and input provenance without performing model exploration."""
    _require(isinstance(report, dict) and report.get("schema_version") in SUPPORTED_SCHEMAS,
             "Unsupported or missing evidence schema; supported versions are 1.0, 1.1 and 1.2")
    try:
        validate_experiment_report(report)
    except (ValueError, TypeError, KeyError) as exc:
        raise EvidenceValidationError(str(exc)) from exc
    original = report.get("original")
    cfg, actions, ttl = _model_record(original, "Original")
    repaired, repair = report.get("repaired"), report.get("repair")
    if repaired is not None:
        _model_record(repaired, "Repaired")
        _require(isinstance(repair, dict), "Repaired analysis has no repair metadata")
        _require(repair.get("base_model_hash") == original["model_hash"]
                 and repair.get("model_hash") == repaired["model_hash"], "Repair provenance mismatch")
        edges = repair.get("edges")
        _require(isinstance(edges, list) and len(edges) <= 60 * 60, "Repair edges are invalid")
        modified = copy.deepcopy(cfg)
        by_name = {action["name"]: action for action in modified["actions"]}
        for edge in edges:
            _require(isinstance(edge, (list, tuple)) and len(edge) == 2 and all(isinstance(x, str) for x in edge),
                     "Every repair edge must contain two action names")
            before, target = edge
            _require(before in by_name and target in by_name and before != target, "Repair edge refers to an unknown or identical action")
            requires = by_name[target].setdefault("requires", [])
            if before not in requires:
                requires.append(before)
        try:
            parse_and_load(json.dumps(modified, ensure_ascii=False, allow_nan=False))
        except (ValueError, TypeError) as exc:
            raise EvidenceValidationError(f"Invalid repaired model: {exc}") from exc
        _require(model_hash(modified) == repaired["model_hash"], "Recorded edges do not produce the repaired model")
        _require(repaired["analysis"]["full_finite_model_check"] is True, "Repaired analysis must be a full finite-model check")
        _require(repair.get("completion_verified") is True and repaired.get("completion_verified") is True,
                 "Repaired analysis lacks its recorded completion check")
        params = (repaired.get("operation") or {}).get("parameters")
        if params is not None:
            for key in ("edges", "method"):
                if key in params:
                    _require(params[key] == repair.get(key), f"Repaired operation parameter {key} is inconsistent")
    else:
        _require(repair is None, "Repair metadata has no repaired model")
    names = {action.actor for action in actions}
    for field in ("game", "minimal_coalitions"):
        payload = report.get(field)
        if payload is None:
            continue
        _payload_provenance(payload, original, field)
        _require(payload.get("idle") in {"halt", "resume"}, f"{field} has invalid idle semantics")
        _require(type(payload.get("require_progress")) is bool, f"{field} lacks explicit progress semantics")
        if field == "game":
            coalition = payload.get("coalition")
            _require(isinstance(coalition, list) and all(isinstance(x, str) for x in coalition)
                     and set(coalition) <= names, "Recorded coalition is invalid")
            _require(type(payload.get("forceable")) is bool, "Game result must be Boolean")
        else:
            coalitions = payload.get("minimal_winning_coalitions")
            _require(isinstance(coalitions, list) and all(isinstance(c, list) and
                     all(isinstance(x, str) for x in c) and set(c) <= names for c in coalitions),
                     "Recorded minimal coalitions are invalid")
        op = payload.get("operation")
        if op and op.get("parameters"):
            for key in ("idle", "require_progress", "coalition"):
                if key in op["parameters"]:
                    _require(op["parameters"][key] == payload.get(key), f"{field} operation parameter {key} is inconsistent")
    for field in ("scheduler", "monitor"):
        _optional_provenance(report.get(field), original, repaired, field)
    if report.get("guided_search") is not None:
        _payload_provenance(report["guided_search"], original, "guided_search")
    comparison = report.get("comparison")
    if comparison is not None:
        _require(isinstance(comparison, dict) and repaired is not None, "Comparison needs a repaired model")
        _require(comparison.get("base_model_hash") == original["model_hash"]
                 and comparison.get("model_hash") == repaired["model_hash"], "Comparison model hashes do not match")
        validate_runtime(comparison.get("runtime"))
        op = comparison.get("operation")
        _require(op is None or isinstance(op, dict), "Comparison operation metadata is invalid")
        if op is not None:
            _require(op.get("parameters") is None or isinstance(op["parameters"], dict), "Comparison operation parameters are invalid")
        for field in ("monitor", "scheduler"):
            _optional_provenance(comparison.get(field), original, repaired, f"comparison.{field}")
    if report.get("runtime") is not None:
        validate_runtime(report["runtime"])
        _require(report["runtime"] == original.get("runtime"), "Top-level runtime differs from the original analysis runtime")


def _same(left, right) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-12)
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[key], right[key]) for key in left)
    if isinstance(left, (tuple, list)) and isinstance(right, (tuple, list)):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


def _recorded_witness_valid(violation: dict, run: dict) -> bool:
    state, by_name = State(), {action.name: action for action in run["acts"]}
    try:
        if len(violation["trace"]) > run["bound"]:
            return False
        for index, row in enumerate(violation["trace"], 1):
            action = by_name[row["action"]]
            updated = apply(state, action)
            if updated is None:
                return False
            state = updated
            current = check_state(state, approval_ttl=run["ttl"])
            if (row.get("step") != index or row.get("time") != state.time
                    or row.get("agent") != action.actor or row.get("type") != action.kind
                    or row.get("violation") != (current.kind if current else None)):
                return False
        current = check_state(state, approval_ttl=run["ttl"])
        return current is not None and current.kind == violation["kind"]
    except (KeyError, TypeError, ValueError):
        return False


def _analysis_projection(record: dict) -> dict:
    analysis = record["analysis"]
    return {"safe_within_bound": analysis["safe_within_bound"], "mode": analysis["mode"],
            "bound": analysis["bound"], "approval_ttl": analysis["approval_ttl"]}


def _scheduler_projection(payload: dict) -> dict:
    return {key: payload.get(key) for key in ("violation", "complete", "executed", "trace", "groups")}


def _monitor_projection(payload: dict) -> dict:
    return {key: payload.get(key) for key in ("abort_probability", "partial_after_effect_probability", "share_complete_when_refused")}


def _guided_projection(payload: dict) -> dict:
    keys = ("repairable", "found", "verified_safe_and_goal_preserving", "k", "critical_path_before",
            "critical_path_after", "relative_cost", "minimality_proven")
    result = {key: payload.get(key) for key in keys if key in payload}
    for key in ("edges", "partial_edges"):
        if key in payload:
            result[key] = sorted([list(edge) for edge in payload[key]])
    return result


def reproduce_report(report: dict) -> dict[str, Any]:
    """Rerun recorded analyses; no UI, shell commands or external source execution."""
    checks, environments, notes = [], [], []
    output = {"schema_version": "1.0", "status": "inconclusive", "semantic_match": None,
              "checks": checks, "environment_checks": environments, "notes": notes,
              "scope": "Reproduction of recorded finite-model analyses using the local engine; no claim about live systems."}
    try:
        validate_report(report)
    except (EvidenceValidationError, ValueError, TypeError, KeyError) as exc:
        output.update(status="error", error=str(exc))
        return output
    is_experiment = report.get("artifact_kind") == "experiment"
    output["artifact_kind"] = "experiment" if is_experiment else "analysis"
    if is_experiment:
        context = report["experiment"]
        output["scope"] = EXPERIMENT_SCOPE
        output["experiment"] = {key: copy.deepcopy(context[key]) for key in (
            "experiment_id", "base_model_hash", "accepted_model_hash", "variant_model_hash",
            "removed_edge", "completion_not_checked", "reproduction_scope", "parent_results_reproduced")}
        notes.append("Experiment context and the exact removed prerequisite passed data validation; no parent analysis was rerun.")
        notes.append("All-actions completion was not checked for the experimental variant.")

    def record(name: str, expected, actual, *, extra_valid: bool = True):
        matched = _same(expected, actual) and extra_valid
        checks.append({"operation": name, "status": "match" if matched else "mismatch",
                       "expected": expected, "actual": actual})

    def environment(name: str, recorded: dict, actual_runtime: dict):
        compared = compare_runtime(recorded.get("runtime"), actual_runtime)
        environments.append({"operation": name, **compared})

    def unavailable(name: str, message: str):
        checks.append({"operation": name, "status": "inconclusive", "reason": message})

    def attempt(name: str, work):
        try:
            return work()
        except Exception as exc:
            checks.append({"operation": name, "status": "inconclusive",
                           "reason": f"Local computation failed: {type(exc).__name__}: {exc}"})
            return None

    original = report["original"]
    analysis = original["analysis"]
    subject_name = "variant" if is_experiment else "original"
    run = attempt(subject_name, lambda: make_run(original["model"], mode=analysis["mode"], bound=analysis["bound"]))
    if run is None:
        return output
    output["current_runtime"] = export_runtime(run["runtime"])
    environment(subject_name, original, run["runtime"])
    expected = _analysis_projection(original)
    actual = {"safe_within_bound": run["result"].safe_within_bound, "mode": run["mode"],
              "bound": run["bound"], "approval_ttl": run["ttl"]}
    witness_ok = analysis.get("violation") is None or _recorded_witness_valid(analysis["violation"], run)
    record(subject_name, expected, actual, extra_valid=witness_ok)
    if not witness_ok:
        notes.append(f"The recorded {subject_name} witness does not replay to its reported violation under the local semantics.")

    after = None
    if report.get("repaired") is not None:
        repair = report["repair"]
        try:
            after = recheck_repair(run, repair["edges"], method=repair.get("method", "recorded"))
        except ValueError as exc:
            if str(exc).startswith("Repair rejected:"):
                checks.append({"operation": "repaired", "status": "mismatch",
                               "expected": {"accepted": True, "completion_verified": True},
                               "actual": {"accepted": False, "reason": str(exc)}})
            else:
                unavailable("repaired", f"Local recheck failed: {exc}")
        except Exception as exc:
            unavailable("repaired", f"Local recheck failed: {type(exc).__name__}: {exc}")
        if after is not None:
            environment("repaired", report["repaired"], after["runtime"])
            expected = {"model_hash": report["repaired"]["model_hash"],
                        "analysis": _analysis_projection(report["repaired"]),
                        "completion_verified": repair["completion_verified"],
                        "critical_path_before": repair.get("critical_path_before"),
                        "critical_path_after": repair.get("critical_path_after"),
                        "relative_cost": repair.get("relative_cost")}
            actual = {"model_hash": after["model_hash"], "analysis": {
                "safe_within_bound": after["result"].safe_within_bound, "mode": after["mode"],
                "bound": after["bound"], "approval_ttl": after["ttl"]},
                "completion_verified": after["completion_verified"],
                "critical_path_before": after["critical_path_before"],
                "critical_path_after": after["critical_path_after"], "relative_cost": after["relative_cost"]}
            record("repaired", expected, actual)

    for field, operation in (("game", "coalition_game"), ("minimal_coalitions", "minimal_coalitions")):
        payload = report.get(field)
        if payload is None:
            continue
        if payload["require_progress"] is not True:
            unavailable(operation, "This Studio adapter supports only require_progress=true; no different semantics were substituted.")
            continue
        parameters = (payload.get("operation") or {}).get("parameters") or {}
        if field == "minimal_coalitions" and parameters.get("max_size") is not None:
            unavailable(operation, "A restricted max_size search is not supported by this Studio adapter; no full search was substituted.")
            continue
        runtime = capture_runtime()
        if field == "game":
            value = attempt(operation, lambda p=payload: run_game(run["acts"], run["ttl"], p["coalition"], idle=p["idle"]))
            if value is not None:
                record(operation, {"forceable": payload["forceable"]}, {"forceable": value["forceable"]})
        else:
            value = attempt(operation, lambda p=payload: run_minimal_coalitions(run["acts"], run["ttl"], idle=p["idle"]))
            if value is not None:
                canonical = lambda p: sorted(sorted(c) for c in p["minimal_winning_coalitions"])
                record(operation, canonical(payload), canonical(value))
        environment(operation, payload, runtime)

    def reproduce_optional(kind: str, payload: dict, local_run: dict, name: str):
        runtime = capture_runtime()
        function = bsp_run if kind == "scheduler" else random_monitor_probability
        projection = _scheduler_projection if kind == "scheduler" else _monitor_projection
        params = (payload.get("operation") or {}).get("parameters")
        if params and ((kind == "scheduler" and params.get("algorithm", "E3") != "E3")
                       or (kind == "monitor" and params.get("scheduler", "uniform_enabled") != "uniform_enabled")):
            unavailable(name, "Recorded scheduler parameters are not supported by this local implementation.")
            return
        value = attempt(name, lambda: function(local_run["acts"], local_run["ttl"]))
        if value is not None:
            record(name, projection(payload), projection(value))
        environment(name, payload, runtime)

    for kind in ("scheduler", "monitor"):
        payload = report.get(kind)
        if payload is None:
            continue
        if {"before", "after"} <= payload.keys():
            reproduce_optional(kind, payload["before"], run, f"{kind}.before")
            if after is not None:
                reproduce_optional(kind, payload["after"], after, f"{kind}.after")
            else:
                unavailable(f"{kind}.after", "The repaired model could not be independently rechecked.")
        else:
            reproduce_optional(kind, payload, run, kind)

    guided = report.get("guided_search")
    if guided is not None:
        params = (guided.get("operation") or {}).get("parameters")
        cap = params.get("max_edges") if isinstance(params, dict) else None
        if cap is None and report["schema_version"] == "1.0":
            cap = 12
            unavailable("guided_repair.parameters", "Legacy 1.0 did not record the edge cap; replay uses the Studio 4.1 default of 12.")
        if type(cap) is not int or not 0 <= cap <= 60 * 60:
            unavailable("guided_repair", "A valid recorded max_edges parameter is unavailable; no cap was guessed.")
        else:
            runtime = capture_runtime()
            value = attempt("guided_repair", lambda: guided_repair(run["acts"], run["ttl"], max_edges=cap))
            if value is not None:
                record("guided_repair", _guided_projection(guided), _guided_projection(value))
            environment("guided_repair", guided, runtime)

    comparison = report.get("comparison")
    if comparison is not None:
        if after is None:
            unavailable("repair_comparison", "The repaired model could not be independently rechecked.")
        else:
            params = (comparison.get("operation") or {}).get("parameters")
            include_monitor = comparison.get("monitor") is not None
            include_schedule = comparison.get("scheduler") is not None
            if params is not None and (params.get("include_monitor") is not include_monitor
                                       or params.get("include_schedule") is not include_schedule):
                record("repair_comparison.parameters", params,
                       {"include_monitor": include_monitor, "include_schedule": include_schedule})
            value = attempt("repair_comparison", lambda: repair_comparison(run, after,
                include_monitor=include_monitor, include_schedule=include_schedule))
            if value is not None:
                environment("repair_comparison", comparison, value["runtime"])
                for kind, projection in (("monitor", _monitor_projection), ("scheduler", _scheduler_projection)):
                    if comparison.get(kind) is not None:
                        for side in ("before", "after"):
                            record(f"repair_comparison.{kind}.{side}", projection(comparison[kind][side]), projection(value[kind][side]))
                            environment(f"repair_comparison.{kind}.{side}", comparison[kind][side], value[kind][side]["runtime"])

    mismatches = [check for check in checks if check["status"] == "mismatch"]
    incomplete = any(check["status"] == "inconclusive" for check in checks)
    unavailable_environment = any(check["status"] == "unavailable" for check in environments)
    changed_environment = any(check["status"] == "different" for check in environments)
    if mismatches:
        output.update(status="mismatch", semantic_match=False)
    elif incomplete:
        output.update(status="inconclusive", semantic_match=None)
    elif unavailable_environment:
        output.update(status="inconclusive", semantic_match=True)
        notes.append("Recorded semantic outputs match, but historical runtime metadata is unavailable for one or more operations.")
    elif changed_environment:
        output.update(status="environment_diff", semantic_match=True)
        notes.append("Recorded semantic outputs match; the current runtime or source fingerprints differ from those recorded.")
    else:
        output.update(status="match", semantic_match=True)
    notes.append("Comparison ignores export times, archive bytes, explored-state counts and representative game plays. Formal event order, values and model times remain semantic data.")
    return output


def result_exit_code(result: dict) -> int:
    return {"match": 0, "environment_diff": 0, "mismatch": 1, "error": 2,
            "inconclusive": 3, "timed_out": 124, "cancelled": 130}.get(result.get("status"), 2)
