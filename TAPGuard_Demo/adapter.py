"""Thin, non-invasive TAPGuard adapter for the interactive AAMAS demo.

All safety, game, and repair verdicts come from the original TAPGuard package.
This module does not reimplement its transition system or security properties.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("TAPGUARD_ROOT", BASE.parent / "TAPGuard")).expanduser().resolve()
if not (ROOT / "tapguard" / "io.py").is_file():
    raise RuntimeError(f"TAPGuard source not found at {ROOT}. Set TAPGUARD_ROOT to the source directory.")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tapguard.actions import Action, apply
from tapguard.explorer import execute_nominal, explore
from tapguard.game import minimal_subversive_coalitions, single_edge_repairs, solve
from tapguard.io import load_scenario
from tapguard.model import State
from tapguard.properties import check_state

MAX_INPUT_BYTES = 1024 * 1024


def analysis_input_hash(actions: list[Action], ttl: int) -> str:
    """Identify the canonical engine input, including policy and action order.

    This is provenance metadata, not a proof or an engine result.  It also lets
    results produced through the adapter be matched to a Studio model without
    requiring the adapter to know the model's optional display metadata.
    """
    def normalise(value):
        if isinstance(value, dict):
            return {key: normalise(item) for key, item in value.items()}
        if isinstance(value, (set, frozenset)):
            return sorted(normalise(item) for item in value)
        if isinstance(value, (list, tuple)):
            return [normalise(item) for item in value]
        return value

    payload = {"actions": [normalise(asdict(action)) for action in actions],
               "approval_ttl": ttl}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def game_semantics(idle: str) -> str:
    if idle not in {"halt", "resume"}:
        raise ValueError("Idle semantics must be 'halt' or 'resume'")
    return ("progress; coalition bursts; irreversible idle" if idle == "halt"
            else "progress; resuming idle (robustness variant)")


# Built-in, small, quickly reproducible models, not fabricated screenshots.
PRESETS: dict[str, str] = {
    "Hermes · shared route (unsafe)": "case_studies/hermes_gateway_race/scenario.json",
    "Guided repair · E7b workflow 7": "demo_scenarios/guided_repair_w7.json",
    "Hermes · isolated routes (repaired)": "case_studies/hermes_gateway_race/scenario_isolated_routes.json",
    "Scheduling · approval expiry": "benchmarks/interleaving_expiry.json",
    "Safe purchase": "benchmarks/safe_purchase.json",
    "Capability · expired": "benchmarks/expired_capability.json",
    "Data provenance · untrusted": "benchmarks/untrusted_provenance.json",
    "Data provenance · verified": "benchmarks/verified_provenance.json",
    "Delegation · scope escalation": "benchmarks/scope_escalation.json",
}


def read_preset(label: str) -> str:
    rel = PRESETS[label]
    # Newly curated E7b model stays outside the manifest-protected engine tree.
    base = BASE if rel.startswith("demo_scenarios/") else ROOT
    path = (base / rel).resolve()
    if not path.is_relative_to(base):
        raise ValueError("Preset path is outside allowed model directories")
    return path.read_text(encoding="utf-8")


def parse_and_load(source: str | bytes) -> tuple[dict, list[Action]]:
    if isinstance(source, bytes):
        if len(source) > MAX_INPUT_BYTES:
            raise ValueError("Scenario exceeds 1 MiB limit")
        source = source.decode("utf-8", errors="strict")
    if len(source.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError("Scenario exceeds 1 MiB limit")
    obj = json.loads(source)
    if not isinstance(obj, dict) or not isinstance(obj.get("actions"), list):
        raise ValueError("Expected a JSON object containing an 'actions' list")
    if len(obj["actions"]) > 60:
        raise ValueError("Demo supports at most 60 actions; use reproduce.sh for large corpora")
    fd, name = tempfile.mkstemp(suffix=".json", prefix="tapguard_demo_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(obj, out)
        cfg, actions = load_scenario(name)  # canonical loader + well-formedness checks
    finally:
        Path(name).unlink(missing_ok=True)
    return cfg, actions


def verify(actions: list[Action], ttl: int, bound: int, nominal: bool = False):
    if type(bound) is not int or not (1 <= bound <= len(actions)):
        raise ValueError("Bound must be between 1 and number of actions")
    if ttl < 0:
        raise ValueError("Approval TTL must be nonnegative")
    fn = execute_nominal if nominal else explore
    return fn(actions, bound, ttl)


def trace_steps(result, actions: list[Action], ttl: int) -> list[dict[str, Any]]:
    if result.violation is None:
        return []
    by_name = {a.name: a for a in actions}
    state = State()
    rows: list[dict[str, Any]] = []
    for idx, name in enumerate(result.violation.state.executed, start=1):
        act = by_name[name]
        state_new = apply(state, act)
        if state_new is None:
            raise ValueError(f"Engine witness replay failed at {name!r}")
        state = state_new
        v = check_state(state, approval_ttl=ttl)
        rows.append({
            "step": idx,
            "action": name,
            "agent": act.actor,
            "type": act.kind,
            "time": state.time,
            "event": state.history[-1],
            "violation": None if v is None else v.kind,
        })
    if state.executed != result.violation.state.executed:
        raise AssertionError("Witness replay mismatch")
    return rows


def replay_state(actions: list[Action], trace: list[dict[str, Any]], index: int) -> State:
    s = State()
    by_name = {a.name: a for a in actions}
    for row in trace[:index]:
        updated = apply(s, by_name[row["action"]])
        if updated is None:
            raise RuntimeError("Invalid engine witness trace")
        s = updated
    return s


def run_game(actions: list[Action], ttl: int, coalition: list[str], *, idle: str = "halt") -> dict[str, Any]:
    if len(actions) > 14:
        raise ValueError("Live game demo is limited to 14 actions to avoid long UI blocking")
    valid_actors = {a.actor for a in actions}
    if not set(coalition) <= valid_actors:
        raise ValueError("Unknown coalition actor")
    semantics = game_semantics(idle)
    result = solve(actions, frozenset(coalition), ttl, idle=idle)
    return {
        "coalition": sorted(coalition),
        "forceable": result.coalition_wins,
        "game_nodes": result.nodes,
        "representative_play": list(result.witness),
        "winning_strategy_decisions": len(result.coalition_strategy),
        "orchestrator_strategy_decisions": len(result.strategy),
        "idle": idle,
        "require_progress": True,
        "semantics": semantics,
        "input_hash": analysis_input_hash(actions, ttl),
        "note": "Representative play alone is not a forceability certificate; the full game strategy covers universal orchestrator moves.",
    }


def run_minimal_coalitions(actions: list[Action], ttl: int, *, idle: str = "halt") -> dict[str, Any]:
    if len(actions) > 12 or len({a.actor for a in actions}) > 7:
        raise ValueError("Minimal coalitions: maximum 12 actions and 7 actors in live demo")
    semantics = game_semantics(idle)
    coalitions, queries = minimal_subversive_coalitions(actions, ttl, idle=idle)
    return {
        "minimal_winning_coalitions": [sorted(c) for c in coalitions],
        "number_of_game_queries": queries,
        "idle": idle,
        "require_progress": True,
        "semantics": semantics,
        "input_hash": analysis_input_hash(actions, ttl),
    }


def find_goal_preserving_repairs(actions: list[Action], ttl: int) -> tuple[tuple[str, str], ...]:
    if len(actions) > 10:
        raise ValueError("Live one-edge repair is limited to 10 actions")
    return single_edge_repairs(
        actions, ttl, goals=frozenset(a.name for a in actions)
    )


def add_dependency(cfg: dict, before: str, after: str) -> dict:
    """Serialisation repair: edge before -> after (after requires before)."""
    result = copy.deepcopy(cfg)
    actions = result["actions"]
    matches = [a for a in actions if a["name"] == after]
    if len(matches) != 1:
        raise ValueError("Unknown or duplicate target action")
    if before not in {a["name"] for a in actions} or before == after:
        raise ValueError("Unknown or self-referential prerequisite")
    matches[0].setdefault("requires", [])
    if before not in matches[0]["requires"]:
        matches[0]["requires"].append(before)
    # Canonical validation; never suppress a bad/cyclic repair.
    parse_and_load(json.dumps(result))
    return result


def report_dict(result, actions: list[Action], ttl: int, bound: int, nominal: bool,
                *, game: dict | None = None, repairs: tuple[tuple[str, str], ...] | None = None) -> dict:
    v = result.violation
    return {
        "tool": "TAPGuard interactive demo · original Python verification engine",
        "backend": "execute_nominal" if nominal else "explore",
        "bound": bound,
        "complete_action_bound": bound == len(actions),
        "approval_ttl": ttl,
        "safe_within_bound": result.safe_within_bound,
        "explored_states": result.explored_states,
        "violation": None if v is None else {
            "kind": v.kind, "message": v.message,
            "trace": trace_steps(result, actions, ttl),
        },
        "game": game,
        "goal_preserving_repairs": None if repairs is None else [list(r) for r in repairs],
    }


def workflow_dot(cfg: dict, trace: list[dict] | None = None, focus: int | None = None,
                 extra_edge: tuple[str, str] | None = None) -> str:
    """DOT is used as a diagram only: engine verdicts always come from TAPGuard."""
    import hashlib
    def q(value: object) -> str:
        return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n') + '"'
    actions = cfg.get("actions", [])
    if len(actions) > 60:
        raise ValueError("Too many actions to render")
    ordered = [] if trace is None else [r["action"] for r in trace]
    active = set(ordered[:focus]) if focus is not None else set(ordered)
    dangerous = ordered[focus-1] if focus and focus == len(ordered) else None
    palette = ["#E8F2FF", "#F1E7FF", "#EAF8F0", "#FFF0E5", "#FCEBF0", "#EBF4FA"]
    lines = [
        "digraph TAPGuard {", 'graph [rankdir=LR, bgcolor="transparent", pad="0.15", nodesep="0.45", ranksep="0.60"];',
        'node [shape=box, style="rounded,filled", color="#B4C2CE", fontname="Helvetica", fontsize=11, penwidth=1.1, margin="0.17,0.12"];',
        'edge [color="#7E91A4", arrowsize=0.7];',
    ]
    for a in actions:
        name = str(a["name"])
        actor = str(a["actor"])
        label = f"{name}\n{actor} · {a['kind']}"
        idx = int(hashlib.sha256(actor.encode()).hexdigest(), 16) % len(palette)
        fill, border, width = palette[idx], "#B4C2CE", 1.1
        if name in active:
            fill, border, width = "#E8F4EE", "#288961", 2.0
        if name == dangerous:
            fill, border, width = "#FFE5E5", "#C34040", 2.2
        lines.append(f'{q(name)} [label={q(label)}, fillcolor={q(fill)}, color={q(border)}, penwidth={width}];')
    existing = set()
    for a in actions:
        for pre in a.get("requires", []):
            key=(str(pre),str(a["name"]))
            if key not in existing:
                lines.append(f'{q(key[0])} -> {q(key[1])};')
                existing.add(key)
    if extra_edge and extra_edge not in existing:
        lines.append(f'{q(extra_edge[0])} -> {q(extra_edge[1])} [style=dashed, color="#357FDC", penwidth=2.1, label="repair"];')
    lines.append("}")
    return "\n".join(lines)
