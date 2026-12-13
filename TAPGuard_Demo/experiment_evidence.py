"""Independent evidence for a checked, isolated "Try a change" variant.

The standard report's analysis subject (``original``) is the variant. Parent
models identify the derivation, not additional reproduced analyses. Export and
context validation never run safety exploration or all-actions completion.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any

from adapter import analysis_input_hash, parse_and_load
from analysis_service import model_hash, validate_repair_link, validate_run
from provenance import validate_runtime
from tapguard.explorer import SearchResult

EXPERIMENT_KIND = "remove_added_prerequisite"
EXPERIMENT_SCOPE = (
    "Only the experimental variant's finite-model safety analysis is reproduced. "
    "All-actions completion is not checked for the variant. Parent models and the "
    "previously accepted repair identify the derivation; their safety or completion "
    "results are not rechecked by this experiment or its reproduction."
)


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _model_reference(run: dict) -> dict:
    return {"model": copy.deepcopy(run["cfg"]), "model_hash": run["model_hash"],
            "input_hash": run["input_hash"]}


def _validate_reference(record: Any, label: str) -> dict:
    _require(isinstance(record, dict) and isinstance(record.get("model"), dict),
             f"{label} model reference is missing")
    cfg = record["model"]
    _require(model_hash(cfg) == record.get("model_hash"), f"{label} model hash mismatch")
    _, actions = parse_and_load(json.dumps(cfg, ensure_ascii=False, allow_nan=False))
    _require(analysis_input_hash(actions, cfg.get("approval_ttl", 30)) == record.get("input_hash"),
             f"{label} engine input hash mismatch")
    return cfg


def _edge(value: Any, label: str) -> tuple[str, str]:
    _require(isinstance(value, (list, tuple)) and len(value) == 2
             and all(isinstance(item, str) for item in value),
             f"{label} must contain two action names")
    return tuple(value)


def _edges(cfg: dict) -> set[tuple[str, str]]:
    return {(before, action["name"]) for action in cfg["actions"]
            for before in action.get("requires", [])}


def validate_experiment_report(report: dict) -> None:
    """Check artifact kind and experiment derivation, using only data validation.

    For standard/legacy reports this merely rejects a misleading experiment
    context. Hash consistency is not authentication of a third-party report;
    the separate reproduction step rechecks the variant's recorded verdict.
    """
    artifact_kind = report.get("artifact_kind", "analysis")
    _require(artifact_kind in {"analysis", "experiment"}, "Unsupported evidence artifact kind")
    context = report.get("experiment")
    if artifact_kind != "experiment":
        _require(context is None, "Experiment context requires an experiment artifact")
        return
    _require(report.get("schema_version") == "1.2", "Experiment evidence requires schema 1.2")
    _require(isinstance(context, dict), "Experiment context is missing")
    _require(context.get("kind") == EXPERIMENT_KIND, "Unsupported experiment kind")
    _require(isinstance(context.get("experiment_id"), str)
             and re.fullmatch(r"[0-9a-f]{32}", context["experiment_id"]), "Invalid experiment identifier")
    _require(context.get("completion_not_checked") is True
             and context.get("reproduction_scope") == "variant_safety_only"
             and context.get("parent_results_reproduced") is False,
             "Experiment safety-only scope is inconsistent")
    _require(report.get("repaired") is None and report.get("repair") is None,
             "An experimental variant must not be exported as an accepted repair")
    for field in ("game", "minimal_coalitions", "scheduler", "monitor", "guided_search", "comparison"):
        _require(report.get(field) is None, "Experiment evidence contains analyses outside its safety-only scope")

    subject = report.get("original")
    _require(isinstance(subject, dict), "Experimental variant analysis is missing")
    variant_cfg = _validate_reference(subject, "Experimental variant")
    analysis = subject.get("analysis")
    _require(isinstance(analysis, dict) and analysis.get("mode") == "exhaustive"
             and analysis.get("bound") == len(variant_cfg["actions"])
             and analysis.get("full_finite_model_check") is True,
             "Experimental variant requires a full exhaustive safety check")
    _require(subject.get("completion_not_checked") is True and "completion_verified" not in subject,
             "Experimental variant must explicitly leave completion unchecked")
    _require(isinstance(subject.get("runtime"), dict), "Experimental variant runtime provenance is missing")
    validate_runtime(subject["runtime"])
    operation = subject.get("operation")
    _require(isinstance(operation, dict) and operation.get("name") == "verify"
             and operation.get("parameters_status") == "recorded",
             "Experimental variant must carry its actual verification operation")
    parameters = operation.get("parameters")
    _require(isinstance(parameters, dict) and parameters.get("mode") == "exhaustive"
             and parameters.get("bound") == len(variant_cfg["actions"])
             and parameters.get("approval_ttl") == variant_cfg.get("approval_ttl", 30)
             and parameters.get("nominal") is False,
             "Experimental variant verification parameters are inconsistent")

    original = context.get("original_model")
    accepted = context.get("accepted_repair")
    original_cfg = _validate_reference(original, "Experiment original")
    accepted_cfg = _validate_reference(accepted, "Experiment accepted repair")
    _require(context.get("base_model_hash") == original["model_hash"]
             and context.get("accepted_model_hash") == accepted["model_hash"]
             and context.get("variant_model_hash") == subject["model_hash"],
             "Experiment model identifiers are inconsistent")
    _require(accepted.get("base_model_hash") == original["model_hash"]
             and accepted.get("completion_verified_at_acceptance") is True,
             "Experiment accepted-repair reference is inconsistent")
    _require(isinstance(accepted.get("method"), str) and 0 < len(accepted["method"]) <= 120,
             "Experiment accepted-repair method is invalid")
    recorded_edges = accepted.get("edges")
    _require(isinstance(recorded_edges, list) and 0 < len(recorded_edges) <= 60 * 60,
             "Experiment accepted-repair edges are invalid")
    edges = [_edge(value, "Accepted repair edge") for value in recorded_edges]
    _require(len(set(edges)) == len(edges), "Experiment accepted-repair edges contain duplicates")
    expected = copy.deepcopy(original_cfg)
    by_name = {action["name"]: action for action in expected["actions"]}
    for before, target in edges:
        _require(before in by_name and target in by_name and before != target,
                 "Experiment repair edge refers to an unknown or identical action")
        requires = by_name[target].setdefault("requires", [])
        if before not in requires:
            requires.append(before)
    _require(model_hash(expected) == accepted["model_hash"],
             "Experiment repair edges do not produce the accepted parent model")
    removed = _edge(context.get("removed_edge"), "Removed prerequisite")
    _require(removed in edges and removed in (_edges(accepted_cfg) - _edges(original_cfg)),
             "Experiment must remove a prerequisite actually added by the accepted repair")
    expected_variant = copy.deepcopy(accepted_cfg)
    target_action = next(action for action in expected_variant["actions"] if action["name"] == removed[1])
    target_action["requires"] = [name for name in target_action.get("requires", []) if name != removed[0]]
    _require(model_hash(expected_variant) == subject["model_hash"],
             "Experimental variant differs from the accepted model beyond the recorded removed prerequisite")


def build_experiment_evidence(original_run: dict, accepted_after: dict, variant: dict) -> dict[str, Any]:
    """Export a completed variant safety check without changing accepted evidence."""
    from evidence import build_evidence
    from reproduction import validate_report

    validate_repair_link(original_run, accepted_after)
    _require(isinstance(variant, dict), "Experimental variant is missing")
    _require(variant.get("error") is None, "Experimental variant has an unresolved computation error")
    _require(variant.get("base_model_hash") == original_run["model_hash"]
             and variant.get("accepted_model_hash") == accepted_after["model_hash"],
             "Experimental variant belongs to a different accepted model pair")
    checked = variant.get("run")
    _require(isinstance(checked, dict), "Recheck the experimental variant before exporting evidence")
    validate_run(checked)
    _require(isinstance(checked.get("result"), SearchResult), "Experimental variant has no engine safety result")
    _require(checked["result"].safe_within_bound is (checked["result"].violation is None),
             "Experimental variant safety result is inconsistent")
    _require(isinstance(variant.get("cfg"), dict) and checked["cfg"] == variant["cfg"]
             and checked["model_hash"] == variant.get("variant_model_hash"),
             "Experimental variant result belongs to a different model")
    source = variant.get("source")
    _require(isinstance(source, (str, bytes)), "Experimental variant source is missing")
    source_cfg, _ = parse_and_load(source)
    _require(model_hash(source_cfg) == checked["model_hash"], "Experimental variant source is stale")
    report = build_evidence(checked)
    report.update(artifact_kind="experiment", scope=report["scope"] + " " + EXPERIMENT_SCOPE)
    report["original"]["completion_not_checked"] = True
    report["experiment"] = {
        "kind": EXPERIMENT_KIND, "experiment_id": variant.get("experiment_id"),
        "base_model_hash": original_run["model_hash"],
        "accepted_model_hash": accepted_after["model_hash"],
        "variant_model_hash": checked["model_hash"],
        "removed_edge": list(_edge(variant.get("removed_edge"), "Removed prerequisite")),
        "completion_not_checked": True, "reproduction_scope": "variant_safety_only",
        "parent_results_reproduced": False,
        "original_model": _model_reference(original_run),
        "accepted_repair": {**_model_reference(accepted_after),
            "base_model_hash": original_run["model_hash"],
            "edges": [list(edge) for edge in accepted_after["edges"]],
            "method": accepted_after["method"], "completion_verified_at_acceptance": True},
    }
    report["interpretation"]["repair"] = EXPERIMENT_SCOPE
    validate_report(report)
    return json.loads(json.dumps(report, ensure_ascii=False, allow_nan=False))
