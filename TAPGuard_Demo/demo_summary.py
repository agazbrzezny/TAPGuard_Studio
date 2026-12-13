"""Three teaching answers derived only from matching, already computed results.

This module never runs an analysis and never uses an expected tour outcome.
Missing, mismatched or narrower records remain explicitly unestablished.
"""
from __future__ import annotations

import math

from analysis_service import validate_repair_link, validate_run
from demo_content import get_tour


def _full_run(value: dict | None) -> dict | None:
    if not isinstance(value, dict):
        return None
    try:
        validate_run(value)
    except (TypeError, ValueError, KeyError):
        return None
    if value["mode"] != "exhaustive" or value["nominal"] or value["bound"] != len(value["acts"]):
        return None
    return value


def _matching(run: dict | None, result: dict | None) -> dict | None:
    if (run is not None and isinstance(result, dict)
            and result.get("model_hash") == run["model_hash"]
            and result.get("input_hash") == run["input_hash"]):
        return result
    return None


def _accepted(session: dict, run: dict | None) -> dict | None:
    after = _full_run(session.get("candidate_run"))
    if run is None or after is None:
        return None
    try:
        validate_repair_link(run, after)
    except (TypeError, ValueError, KeyError):
        return None
    if ([tuple(edge) for edge in after["edges"]]
            != [tuple(edge) for edge in session.get("selected_edges", [])]):
        return None
    return after


def _comparison_pair(session: dict, key: str, run: dict | None, after: dict | None) -> dict | None:
    comparison = session.get("comparison")
    if (run is None or after is None or not isinstance(comparison, dict)
            or comparison.get("base_model_hash") != run["model_hash"]
            or comparison.get("model_hash") != after["model_hash"]):
        return None
    pair = comparison.get(key)
    if (not isinstance(pair, dict) or _matching(run, pair.get("before")) is None
            or _matching(after, pair.get("after")) is None):
        return None
    return pair


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _percentage(value) -> str:
    return f"{100 * value:.2f}%" if _number(value) and 0 <= value <= 1 else "Not checked"


def _safety(run: dict | None) -> str:
    if run is None:
        return "Not checked: no matching full-model verification."
    result = run["result"]
    if result.violation is not None:
        return f"A reachable violation was found: {result.violation.kind}."
    if result.safe_within_bound:
        return "No reachable violation in the full finite model."
    return "The recorded result did not establish full-model safety."


def _card(question: str, answer: str, details: list[str], scope: str) -> dict:
    return {"question": question, "answer": answer, "details": details, "scope": scope}


def _schedule_text(result: dict | None) -> str:
    if result is None:
        return "Not checked."
    if "violation" not in result or type(result.get("complete")) is not bool:
        return "Not established by the recorded schedule result."
    safety = f"violation {result['violation']}" if result["violation"] else "no violation observed"
    completion = "all actions completed" if result["complete"] else "not all actions completed"
    return f"{safety}; {completion}."


def _repair_text(after: dict | None) -> str:
    if after is None:
        return "Not established: no current independent safety-and-completion recheck."
    return "No reachable violation; every maximal run completes all actions."


def _forceability(game: dict | None) -> str:
    if game is None or type(game.get("forceable")) is not bool:
        return "Not checked: no matching coalition-game result."
    names = ", ".join(game.get("coalition", [])) or "the empty coalition"
    return (f"Yes. Coalition {names} can force a violation." if game["forceable"]
            else f"The checked coalition {names} cannot force a violation under these semantics; other coalitions were not checked.")


def build_demo_summary(session: dict) -> dict:
    """Build concise answers without changing session state or invoking a solver."""
    tour = get_tour(session["tour_id"])
    run = _full_run(session.get("baseline_run"))
    after = _accepted(session, run)
    game = _matching(run, session.get("game_result"))
    if tour.id == "hermes":
        nominal = session.get("nominal_run")
        nominal_detail = "Listed-order result: not checked."
        if isinstance(nominal, dict) and run is not None:
            try:
                validate_run(nominal)
                if (nominal["model_hash"] == run["model_hash"] and nominal["input_hash"] == run["input_hash"]
                        and nominal["mode"] == "nominal" and nominal["nominal"]):
                    violation = nominal["result"].violation
                    nominal_detail = (f"Listed order: violation {violation.kind}." if violation
                                      else "Listed order: no violation observed.")
            except (TypeError, ValueError, KeyError):
                pass
        repair_details = ["Added prerequisites: " + ", ".join(f"{x} → {y}" for x, y in after["edges"]) + "."] if after else []
        return {
            "title": "What this run established",
            "answers": [
                _card(tour.questions[0], _safety(run), [nominal_detail],
                      "Safety reachability in the original finite model."),
                _card(tour.questions[1], _forceability(game),
                      ["Game semantics: " + str(game["semantics"]) + "."] if game and game.get("semantics") else [],
                      "Original-model game only. Repaired-model forceability was not checked."),
                _card(tour.questions[2], _repair_text(after), repair_details,
                      "Safety and all-actions completion were checked separately." if after
                      else "Safety alone would not establish completion."),
            ],
            "scope": "Retrospective formal model; not a verification or patch of the Hermes implementation.",
        }

    schedule_pair = _comparison_pair(session, "scheduler", run, after)
    monitor_pair = _comparison_pair(session, "monitor", run, after)
    schedule_before = schedule_pair["before"] if schedule_pair else _matching(run, session.get("scheduler_result"))
    monitor_before = monitor_pair["before"] if monitor_pair else _matching(run, session.get("monitor_result"))
    schedule_after = schedule_pair["after"] if schedule_pair else None
    monitor_after = monitor_pair["after"] if monitor_pair else None
    monitor_answer = ("Original refusal: " + _percentage(monitor_before.get("abort_probability")) + "."
                      if monitor_before else "Original monitor refusal: Not checked.")
    if monitor_after:
        monitor_answer += " Repaired refusal: " + _percentage(monitor_after.get("abort_probability")) + "."
    else:
        monitor_answer += " Repaired refusal: Not checked."
    partial = ("Refusal after an earlier effect: original "
               + _percentage(monitor_before.get("partial_after_effect_probability"))
               if monitor_before else "Refusal after an earlier effect: original Not checked")
    partial += (", repaired " + _percentage(monitor_after.get("partial_after_effect_probability")) + "."
                if monitor_after else "; repaired Not checked.")
    cost_answer = "Not established: no current independent safety-and-completion recheck."
    cost_details = []
    if after:
        cost_details.append(_repair_text(after))
        cost_details.append(f"Added prerequisites: {len(after['edges'])}.")
        before_cost, after_cost = after.get("critical_path_before"), after.get("critical_path_after")
        if _number(before_cost) and _number(after_cost):
            line = f"Critical path: {before_cost:g} → {after_cost:g} model-time units."
            if before_cost and _number(after.get("relative_cost")):
                line += f" Change: {100 * after['relative_cost']:+.1f}%."
            elif before_cost == 0:
                line += " Percentage change is undefined for a zero starting path."
            cost_answer = line
        else:
            cost_answer = "Critical-path cost: not recorded."
    forceability_note = "Forceability: not checked in this tour." if game is None else "Recorded original-model game: " + _forceability(game)
    return {
        "title": "What this run established",
        "answers": [
            _card(tour.questions[0], "Original E3 schedule: " + _schedule_text(schedule_before),
                  ["Repaired E3 schedule: " + _schedule_text(schedule_after), "Full original-model check: " + _safety(run)],
                  "One modeled super-step schedule, not an all-interleavings proof or a framework execution."),
            _card(tour.questions[1], monitor_answer, [partial],
                  "Exact finite-model calculation with uniform enabled-action choices. Refusal blocks the unsafe effect; it measures unavailable completion."),
            _card(tour.questions[2], cost_answer, cost_details,
                  "Model-time cost, not measured deployment latency. The heuristic does not prove a minimum repair."),
        ],
        "scope": "Finite-model results. Safety and all-actions completion are separate checks. " + forceability_note,
    }
