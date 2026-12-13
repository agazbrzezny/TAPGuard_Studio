"""Portable, provenance-checked evidence for TAPGuard's formal JSON models.

Building or exporting evidence never runs a solver.  Only already computed,
matching analysis records are accepted.  The bundle is an application report,
not a machine-checked proof or a verification of framework implementation code.
"""
from __future__ import annotations

import copy
import html
import io
import json
from datetime import datetime, timezone
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from adapter import report_dict
from analysis_service import model_hash, validate_repair_link, validate_run
from provenance import export_runtime
from version import EVIDENCE_SCHEMA_VERSION, STUDIO_VERSION, SUPPORTED_EVIDENCE_SCHEMAS

SCHEMA_VERSION = EVIDENCE_SCHEMA_VERSION
MODEL_SCOPE = (
    "Results concern the supplied finite TAPGuard JSON model with atomic, single-use actions "
    "and explicit prerequisites. They do not verify live agents, LLM outputs, or upstream "
    "framework source code. Unmodelled behaviour is outside these claims."
)


def _analysis(run: dict) -> dict:
    result = report_dict(run["result"], run["acts"], run["ttl"],
                         run["bound"], run["nominal"])
    result.pop("game", None)
    result.pop("goal_preserving_repairs", None)
    exhaustive = run["bound"] == len(run["acts"]) and not run["nominal"]
    if run["result"].violation is not None:
        verdict = "violation_found"
        claim = "A reachable policy violation was found in the supplied formal model."
    elif exhaustive:
        verdict = "no_reachable_violation"
        claim = "No reachable policy violation in the supplied finite model (full action-bound exploration)."
    else:
        verdict = "no_violation_in_limited_check"
        claim = ("No violation was observed in the listed-order check. This is not a complete model-safety claim."
                 if run["nominal"] else
                 "No violation was found within the selected action bound. This is not a complete model-safety claim.")
    result.update(mode=run["mode"], action_count=len(run["acts"]),
                  full_finite_model_check=exhaustive, verdict=verdict, claim=claim)
    return result


def _model_record(run: dict) -> dict:
    return {"model": copy.deepcopy(run["cfg"]), "model_hash": run["model_hash"],
            "input_hash": run["input_hash"], "analysis": _analysis(run),
            "runtime": export_runtime(run.get("runtime")),
            "operation": copy.deepcopy(run.get("operation")),
            "runtime_status": "recorded" if run.get("runtime") else "unavailable"}


def _checked_payload(payload: dict | None, run: dict, label: str) -> dict | None:
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must be an analysis record")
    keys = [key for key in ("model_hash", "input_hash") if key in payload]
    if not keys:
        raise ValueError(f"{label} has no model provenance; recompute it before export")
    for key in keys:
        if payload[key] != run[key]:
            raise ValueError(f"{label} belongs to a different model ({key} mismatch)")
    checked = copy.deepcopy(payload)
    if "runtime" in checked:
        checked["runtime"] = export_runtime(checked["runtime"])
    checked["runtime_status"] = "recorded" if checked.get("runtime") else "unavailable"
    return checked


def _checked_optional(payload: dict | None, run: dict, after: dict | None,
                      label: str) -> dict | None:
    if payload is not None and isinstance(payload, dict) and {"before", "after"} <= payload.keys():
        if after is None:
            raise ValueError(f"{label} comparison needs a matching repaired analysis")
        return {"before": _checked_payload(payload["before"], run, f"{label} before"),
                "after": _checked_payload(payload["after"], after, f"{label} after")}
    return _checked_payload(payload, run, label)


def build_evidence(run: dict, *, after: dict | None = None, game: dict | None = None,
                   minimal: dict | None = None, scheduler: dict | None = None,
                   monitor: dict | None = None, guided: dict | None = None,
                   demo_context: dict | None = None,
                   comparison: dict | None = None) -> dict[str, Any]:
    validate_run(run)
    if after is not None:
        validate_repair_link(run, after)
    if demo_context is not None and not isinstance(demo_context, dict):
        raise ValueError("Demo context must be a dictionary")
    if demo_context is not None:
        for key in ("model_hash", "input_hash"):
            if key in demo_context and demo_context[key] != run[key]:
                raise ValueError("Demo context belongs to a different original model")
    checked_game = _checked_payload(game, run, "Coalition game")
    checked_minimal = _checked_payload(minimal, run, "Minimal coalitions")
    for label, value in (("Coalition game", checked_game), ("Minimal coalitions", checked_minimal)):
        if value is not None and value.get("idle") not in {"halt", "resume"}:
            raise ValueError(f"{label} is missing its explicit idle semantics")
    checked_comparison = None
    if comparison is not None:
        if after is None:
            raise ValueError("A repair comparison requires the repaired analysis")
        if (comparison.get("base_model_hash") != run["model_hash"]
                or comparison.get("model_hash") != after["model_hash"]):
            raise ValueError("Repair comparison belongs to a different model pair")
        checked_comparison = {
            "base_model_hash": run["model_hash"], "model_hash": after["model_hash"],
            "monitor": _checked_optional(comparison.get("monitor"), run, after, "Monitor comparison"),
            "scheduler": _checked_optional(comparison.get("scheduler"), run, after, "Scheduler comparison"),
            "runtime": export_runtime(comparison.get("runtime")),
            "operation": copy.deepcopy(comparison.get("operation")),
            "runtime_status": "recorded" if comparison.get("runtime") else "unavailable"}
    report = {
        "schema_version": SCHEMA_VERSION,
        "studio_version": STUDIO_VERSION,
        "artifact_kind": "analysis",
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "engine": {"name": "TAPGuard", "release": "R7", "integration": "Python core selected by the adapter",
                   "recorded_manifest_status": (run.get("runtime") or {}).get("core", {}).get("manifest_check", "unavailable")},
        "runtime": export_runtime(run.get("runtime")),
        "runtime_status": "recorded" if run.get("runtime") else "unavailable",
        "provenance_note": "Runtime and source fingerprints are captured during analysis, not invented at export. Missing historical metadata remains unavailable. Manifest consistency is not an authenticated signature.",
        "scope": MODEL_SCOPE,
        "hash_algorithm": "SHA-256; canonical JSON model and canonical parsed engine input",
        "original": _model_record(run),
        "repaired": None if after is None else _model_record(after),
        "repair": None,
        "game": checked_game,
        "minimal_coalitions": checked_minimal,
        "scheduler": _checked_optional(scheduler, run, after, "Scheduler"),
        "monitor": _checked_optional(monitor, run, after, "Monitor"),
        "guided_search": _checked_payload(guided, run, "Guided repair search"),
        "comparison": checked_comparison,
        "demo_context": copy.deepcopy(demo_context),
        "interpretation": {
            "game": "Forceability is distinct from the existence of one unsafe execution; idle and progress semantics are explicit.",
            "representative_play": "A representative play alone is not a forceability certificate.",
            "scheduler": "E3 super-step scheduling is a local model simulation, not a live LangGraph execution.",
            "monitor": "E2 refusal probability uses a uniform-enabled-action scheduler; it is not a measured deployment failure rate.",
            "repair": "Ordering repairs are rechecked for finite-model safety and all-action completion. Guided search does not prove minimum repair size or minimum delay.",
            "proof": "This report is reproducibility evidence, not a kernel-checked proof certificate."},
    }
    if after is not None:
        report["repaired"]["completion_verified"] = after["completion_verified"]
        report["repair"] = {
            "method": after["method"], "edges": [list(edge) for edge in after["edges"]],
            "base_model_hash": run["model_hash"], "model_hash": after["model_hash"],
            "completion_verified": after["completion_verified"],
            "completion_scope": "Every maximal run completes all actions in the repaired finite model.",
            "critical_path_before": after["critical_path_before"],
            "critical_path_after": after["critical_path_after"],
            "relative_cost": after["relative_cost"],
            "cost_scope": "Critical path of model action delays; not measured wall-clock runtime.",
            "minimality_proven": False,
        }
    # This also rejects unsupported payload types and non-finite numeric values
    # before a download button is offered, and returns an independent plain DTO.
    return json.loads(json.dumps(report, ensure_ascii=False, allow_nan=False))


def _validate_export(report: dict) -> None:
    if report.get("schema_version") not in SUPPORTED_EVIDENCE_SCHEMAS:
        raise ValueError("Unsupported evidence schema version")
    from experiment_evidence import validate_experiment_report
    validate_experiment_report(report)
    original = report["original"]
    if model_hash(original["model"]) != original["model_hash"]:
        raise ValueError("Exported original model does not match its recorded hash")
    repaired = report.get("repaired")
    repair = report.get("repair")
    if repaired is not None:
        if model_hash(repaired["model"]) != repaired["model_hash"]:
            raise ValueError("Exported repaired model does not match its recorded hash")
        if (repair is None or repair.get("base_model_hash") != original["model_hash"]
                or repair.get("model_hash") != repaired["model_hash"]):
            raise ValueError("Exported repair provenance is inconsistent")


def run_summary(report: dict) -> str:
    _validate_export(report)
    original = report["original"]
    analysis = original["analysis"]
    experiment = report.get("experiment")
    title = "experimental variant evidence" if experiment is not None else "verification evidence"
    heading = "EXPERIMENTAL VARIANT — SAFETY ONLY" if experiment is not None else "ORIGINAL MODEL"
    lines = [f"TAPGuard Studio {report['studio_version']} — {title}",
             "Engine: TAPGuard R7 (Python core selected by the adapter)", "", heading,
             f"Model SHA-256: {original['model_hash']}",
             f"Analysis mode: {analysis['mode']}",
             f"Action bound: {analysis['bound']} / {analysis['action_count']}",
             f"Approval TTL: {analysis['approval_ttl']}",
             f"Result: {analysis['claim']}",
             f"Explored states: {analysis['explored_states']}"]
    runtime = original.get("runtime")
    if runtime:
        lines.extend([f"Recorded Python: {runtime.get('python', {}).get('version', 'unavailable')}",
                      f"Recorded core manifest: {runtime.get('core', {}).get('manifest_check', 'unavailable')}",
                      f"Runtime fingerprint: {runtime.get('fingerprint', 'unavailable')}"])
    else:
        lines.append("Historical runtime metadata: unavailable; not reconstructed at export.")
    if analysis.get("violation"):
        violation = analysis["violation"]
        lines.extend([f"Violation: {violation['kind']}", f"Explanation: {violation['message']}",
                      "Witness: " + " → ".join(row["action"] for row in violation["trace"])])
    if experiment is not None:
        lines.extend(["", "EXPERIMENT CONTEXT",
                      f"Experiment ID: {experiment['experiment_id']}",
                      f"Original parent SHA-256: {experiment['base_model_hash']}",
                      f"Previously accepted repair SHA-256: {experiment['accepted_model_hash']}",
                      "Removed prerequisite: " + " → ".join(experiment["removed_edge"]),
                      "Variant all-actions completion: NOT CHECKED.",
                      "Parent safety/completion results: context only; NOT REPRODUCED by this experiment.",
                      "variant.json and original.json both contain this experimental variant, the analysis subject.",
                      "The previously accepted repair remains a separate evidence artifact."])
    if report.get("repair") is not None:
        repair, repaired = report["repair"], report["repaired"]
        lines.extend(["", "RECHECKED REPAIR", f"Method: {repair['method']}",
                      "Added prerequisites: " + (", ".join(f"{a} → {b}" for a, b in repair["edges"]) or "none"),
                      f"Repaired model SHA-256: {repaired['model_hash']}",
                      f"Result: {repaired['analysis']['claim']}",
                      f"Explored states: {repaired['analysis']['explored_states']}",
                      "Completion: every maximal run completes all model actions.",
                      f"Critical path: {repair['critical_path_before']} → {repair['critical_path_after']} model-time units.",
                      "No claim of globally minimum repair size or delay."])
    if report.get("game") is not None:
        game = report["game"]
        outcome = "CAN" if game["forceable"] else "CANNOT"
        lines.extend(["", "COALITION GAME",
                      "Controlled actors: " + (", ".join(game["coalition"]) or "none"),
                      f"Result: the coalition {outcome} force a violation under the recorded game semantics.",
                      f"Semantics: {game['semantics']}"])
    if report.get("minimal_coalitions") is not None:
        minimal = report["minimal_coalitions"]
        coalitions = minimal["minimal_winning_coalitions"]
        lines.extend(["", "MINIMAL WINNING COALITIONS",
                      "Coalitions: " + ("; ".join("{" + ", ".join(c) + "}" for c in coalitions) or "none"),
                      f"Semantics: {minimal['semantics']}"])
    lines.extend(["", "SCOPE", report["scope"], report["interpretation"]["proof"]])
    return "\n".join(lines) + "\n"


def evidence_zip(report: dict) -> bytes:
    _validate_export(report)
    summary = run_summary(report)
    def encode(value):
        return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>TAPGuard verification evidence</title><style>"
            "body{font:16px/1.55 system-ui,sans-serif;max-width:64rem;margin:2rem auto;padding:0 1rem}"
            "pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}</style></head>"
            "<body><main><pre>" + html.escape(summary, quote=True) + "</pre></main></body></html>")
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("original.json", encode(report["original"]["model"]))
        if report.get("artifact_kind") == "experiment":
            archive.writestr("variant.json", encode(report["original"]["model"]))
        if report.get("repaired") is not None:
            archive.writestr("repaired.json", encode(report["repaired"]["model"]))
        archive.writestr("report.json", encode(report))
        archive.writestr("summary.txt", summary)
        archive.writestr("summary.html", page)
    return buffer.getvalue()
