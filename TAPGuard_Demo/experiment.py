"""Isolated, optional model variants for Guided Demo's "Try a change" panel.

Only an actually added repair prerequisite may be removed. This module never
modifies an accepted run, executes a solver, or predicts the variant's verdict.
"""
from __future__ import annotations

import copy
import json
from uuid import uuid4

from adapter import parse_and_load
from analysis_service import model_hash, validate_repair_link, validate_run


def _edges(cfg: dict) -> set[tuple[str, str]]:
    return {(before, action["name"]) for action in cfg["actions"]
            for before in action.get("requires", [])}


def added_prerequisites(run: dict, after: dict) -> list[tuple[str, str]]:
    """Return recorded repair edges which are absent from the original model."""
    validate_repair_link(run, after)
    actual_additions = _edges(after["cfg"]) - _edges(run["cfg"])
    result = []
    for item in after["edges"]:
        edge = tuple(item)
        if edge in actual_additions and edge not in result:
            result.append(edge)
    return result


def make_variant(run: dict, after: dict, edge: tuple[str, str]) -> dict:
    """Remove precisely one selected added prerequisite from a repaired copy."""
    edge = tuple(edge)
    if edge not in added_prerequisites(run, after):
        raise ValueError("Choose a prerequisite actually added by the accepted repair.")
    cfg = copy.deepcopy(after["cfg"])
    before, target = edge
    action = next(item for item in cfg["actions"] if item["name"] == target)
    original_requires = list(action.get("requires", []))
    action["requires"] = [item for item in original_requires if item != before]
    source = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    parse_and_load(source)
    if _edges(after["cfg"]) - _edges(cfg) != {edge} or _edges(cfg) - _edges(after["cfg"]):
        raise AssertionError("The experiment must remove exactly the selected prerequisite.")
    return {
        "experiment_id": uuid4().hex,
        "base_model_hash": run["model_hash"],
        "accepted_model_hash": after["model_hash"],
        "variant_model_hash": model_hash(cfg),
        "removed_edge": edge, "source": source, "cfg": cfg,
        "diff": [{"Action": target, "Field": "requires",
                  "Checked repair": ", ".join(original_requires) or "None",
                  "Experimental variant": ", ".join(action["requires"]) or "None"}],
        "run": None, "error": None,
    }


def matches_repair(variant: dict | None, run: dict, after: dict) -> bool:
    return bool(variant and variant.get("base_model_hash") == run.get("model_hash")
                and variant.get("accepted_model_hash") == after.get("model_hash"))


def accept_variant_result(variant: dict, checked: dict) -> None:
    """Accept only a full check of this exact experimental model."""
    validate_run(checked)
    if (checked["model_hash"] != variant["variant_model_hash"]
            or checked["mode"] != "exhaustive" or checked["nominal"]
            or checked["bound"] != len(checked["acts"])):
        raise ValueError("The experiment result belongs to a different model or analysis scope.")
    variant["run"] = checked
    variant["error"] = None


def comparison_rows(after: dict, variant: dict) -> list[dict]:
    """Describe the actual returned verdict without treating it as a repair."""
    checked = variant.get("run")
    if checked is None:
        raise ValueError("Recheck the experimental variant before comparing results.")
    violation = checked["result"].violation
    verdict = (f"Violation: {violation.kind}" if violation
               else "No reachable violation in the full finite model")
    return [
        {"Property": "Safety result", "Checked repair": "No reachable violation in the full finite model",
         "Experimental variant": verdict},
        {"Property": "All-actions completion", "Checked repair": "Independently verified",
         "Experimental variant": "Not checked by this safety experiment"},
        {"Property": "Removed prerequisite", "Checked repair": "None",
         "Experimental variant": " → ".join(variant["removed_edge"])},
    ]
