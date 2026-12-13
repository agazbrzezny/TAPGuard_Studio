"""Live, isolated Guided Demo for TAPGuard Studio.

Navigation never invokes a verifier. Explicit action callbacks call the same
analysis services used by Studio and retain the resulting records separately.
No expected verdict, trace, game result or repair is hard-coded in this module.
"""
from __future__ import annotations

import hashlib
import json
from uuid import uuid4
from typing import Callable

import streamlit as st

from adapter import parse_and_load, read_preset, trace_steps
from analysis_service import model_hash, stamp_result, validate_repair_link, validate_run
from demo_content import SESSION_VERSION, TOURS, get_tour
from demo_summary import build_demo_summary
from evidence import build_evidence, evidence_zip, run_summary
from experimental_extensions import table_for_bsp
from experiment import (accept_variant_result, added_prerequisites, comparison_rows,
                        make_variant, matches_repair)
from jobs import cancel_job, dispose_job, poll_job, start_job
from job_ui import render_job
from explain import witness_explanation
from ui_graph import graph_dot
from ui_style import e, verdict_html

SESSION_KEY = "guided_session"


def new_session(tour_id: str = "hermes") -> dict:
    """Load a curated input, without executing an analysis."""
    tour = get_tour(tour_id)
    source = read_preset(tour.preset)
    cfg, actions = parse_and_load(source)
    return {
        "version": SESSION_VERSION, "session_id": uuid4().hex, "tour_id": tour_id, "step_id": "workflow",
        "source": source, "preview_cfg": cfg, "preview_actions": actions,
        "visited": ["workflow"], "baseline_run": None, "nominal_run": None,
        "trace": [], "trace_index": 0, "trace_seen": False,
        "game_result": None, "scheduler_result": None, "monitor_result": None,
        "repairs": None, "selected_edges": [], "guided_result": None,
        "candidate_run": None, "comparison": None, "evidence": None,
        "evidence_bytes": None, "evidence_summary": None, "error": None,
        "finished": False,
    }


def _full_run(session: dict) -> dict | None:
    run = session.get("baseline_run")
    if (not run or run.get("mode") != "exhaustive" or run.get("nominal")
            or run.get("bound") != len(run.get("acts", []))):
        return None
    return run


def _current_result(session: dict, key: str) -> bool:
    run, result = _full_run(session), session.get(key)
    return bool(run and isinstance(result, dict)
                and result.get("model_hash") == run.get("model_hash")
                and result.get("input_hash") == run.get("input_hash"))


def repair_search_done(session: dict) -> bool:
    if session.get("tour_id") == "hermes":
        return session.get("repairs") is not None
    return _current_result(session, "guided_result")


def has_accepted_repair(session: dict) -> bool:
    run, after = _full_run(session), session.get("candidate_run")
    if not run or not isinstance(after, dict):
        return False
    result = after.get("result")
    return bool(
        after.get("base_model_hash") == run.get("model_hash")
        and after.get("mode") == "exhaustive"
        and not after.get("nominal")
        and after.get("bound") == len(after.get("acts", []))
        and after.get("completion_verified") is True
        and result is not None and result.safe_within_bound
        and result.violation is None
        and [tuple(edge) for edge in after.get("edges", [])]
        == [tuple(edge) for edge in session.get("selected_edges", [])]
    )


def _current_comparison(session: dict) -> bool:
    comparison = session.get("comparison")
    return bool(has_accepted_repair(session) and comparison
                and comparison.get("base_model_hash") == session["baseline_run"]["model_hash"]
                and comparison.get("model_hash") == session["candidate_run"]["model_hash"]
                and comparison.get("monitor") is not None
                and comparison.get("scheduler") is not None)


def can_enter(session: dict, step_id: str) -> bool:
    """Pure navigation guards: evaluated from recorded live results only."""
    tour = get_tour(session["tour_id"])
    ids = [step.id for step in tour.steps]
    if step_id not in ids:
        return False
    index = ids.index(step_id)
    if index == 0:
        return True
    if not can_enter(session, ids[index - 1]):
        return False
    previous = ids[index - 1]
    if previous == "workflow":
        return bool(session.get("source") and session.get("preview_actions"))
    if previous == "verification":
        return _full_run(session) is not None
    if previous == "schedule":
        return _current_result(session, "scheduler_result") and _current_result(session, "monitor_result")
    if previous == "counterexample":
        run = _full_run(session)
        return bool(run and (run["result"].violation is None
                             or not session.get("trace") or session.get("trace_seen")))
    if previous == "coalition":
        return _current_result(session, "game_result")
    if previous == "repair":
        return repair_search_done(session)
    if previous == "recheck":
        # An unexpected search failure can still be exported as evidence. It
        # never enables "Finish demo" or receives a verified-repair verdict.
        if repair_search_done(session) and not session.get("selected_edges"):
            return True
        return has_accepted_repair(session) and (session["tour_id"] == "hermes" or _current_comparison(session))
    return False


def can_next(session: dict) -> bool:
    ids = [step.id for step in get_tour(session["tour_id"]).steps]
    index = ids.index(session["step_id"])
    if index == len(ids) - 1:
        return can_finish(session) and not session.get("finished")
    return can_enter(session, ids[index + 1])


def can_finish(session: dict) -> bool:
    """A final summary needs the same current results as a finished tour."""
    if not has_accepted_repair(session) or not can_enter(session, "evidence"):
        return False
    report = session.get("evidence")
    if not isinstance(report, dict):
        return False
    original, repaired = report.get("original"), report.get("repaired")
    run, after = session["baseline_run"], session["candidate_run"]
    return bool(isinstance(original, dict) and isinstance(repaired, dict)
                and original.get("model_hash") == run["model_hash"]
                and original.get("input_hash") == run["input_hash"]
                and repaired.get("model_hash") == after["model_hash"]
                and repaired.get("input_hash") == after["input_hash"])


def _session() -> dict:
    return st.session_state[SESSION_KEY]


def _clear_evidence(session: dict) -> None:
    for key in ("evidence", "evidence_bytes", "evidence_summary"):
        session[key] = None
    session["finished"] = False


def _clear_candidate(session: dict) -> None:
    _reset_experiment()
    session["candidate_run"] = None
    session["comparison"] = None
    _clear_evidence(session)


def _clear_analyses(session: dict) -> None:
    for key in ("baseline_run", "nominal_run", "game_result", "scheduler_result",
                "monitor_result", "repairs", "guided_result"):
        session[key] = None
    session.update(trace=[], trace_index=0, trace_seen=False, selected_edges=[])
    _clear_candidate(session)
    for key in ("gd_repair_choice", "gd_trace_index"):
        st.session_state.pop(key, None)


def _restart(tour_id: str | None = None) -> None:
    """Widget cleanup runs as a callback, before any new widgets are created."""
    cancel_guided_job()
    selected = tour_id or st.session_state.get("gd_tour_id") or _session()["tour_id"]
    for key in list(st.session_state):
        if str(key).startswith("gd_"):
            st.session_state.pop(key, None)
    st.session_state["gd_tour_id"] = selected
    st.session_state[SESSION_KEY] = new_session(selected)


def _change_tour() -> None:
    _restart(st.session_state["gd_tour_id"])


def _navigate(step_id: str) -> None:
    session = _session()
    if can_enter(session, step_id):
        if step_id != session["step_id"]:
            cancel_guided_job("Analysis cancelled when moving to another tour step.")
        session["step_id"] = step_id
        if step_id not in session["visited"]:
            session["visited"].append(step_id)
        session["error"] = None


def _next() -> None:
    session = _session()
    if not can_next(session):
        return
    steps = get_tour(session["tour_id"]).steps
    index = [step.id for step in steps].index(session["step_id"])
    if index == len(steps) - 1:
        session["finished"] = True
    else:
        _navigate(steps[index + 1].id)


def _set_trace_index(index: int) -> None:
    session = _session()
    session["trace_index"] = max(0, min(len(session["trace"]), int(index)))
    st.session_state["gd_trace_index"] = session["trace_index"]
    if session["trace_index"] == len(session["trace"]):
        session["trace_seen"] = True


def _trace_slider_changed() -> None:
    # A reset in the same rerun may already have removed this slider.
    position = st.session_state.get("gd_trace_index")
    if position is not None:
        _set_trace_index(position)


def _select_repair() -> None:
    cancel_guided_job("Analysis cancelled because the selected repair changed.")
    session = _session()
    selected = tuple(st.session_state["gd_repair_choice"])
    if selected not in (session.get("repairs") or ()):
        session["error"] = "The selected prerequisite is no longer a current repair candidate. Search again."
        return
    session["selected_edges"] = [selected]
    _clear_candidate(session)
    session["error"] = None


def _job_active() -> bool:
    return st.session_state.get("gd_job") is not None


def cancel_guided_job(reason: str = "Analysis cancelled. No new result was accepted.") -> None:
    """Invalidate the recipient first, then stop and dispose the actual worker."""
    record = st.session_state.pop("gd_job", None)
    if record is None:
        return
    job = record["job"]
    try:
        cancel_job(job)
    finally:
        dispose_job(job)
    st.session_state["gd_job_notice"] = {"state": "cancelled", "message": reason}


def _job_context(action: str) -> dict:
    session = _session()
    context = {"session_id": session["session_id"], "tour_id": session["tour_id"],
               "step_id": session["step_id"],
               "source_hash": hashlib.sha256(session["source"].encode("utf-8")).hexdigest()}
    if action != "verify":
        run = session.get("baseline_run")
        context["baseline_hash"] = None if run is None else run["model_hash"]
    if action in {"recheck", "compare", "experiment"}:
        context["edges"] = [list(edge) for edge in session["selected_edges"]]
    if action in {"compare", "experiment"}:
        after = session.get("candidate_run")
        context["candidate_hash"] = None if after is None else after["model_hash"]
    if action == "experiment":
        variant = st.session_state.get("gd_experiment")
        context["experiment_id"] = None if variant is None else variant["experiment_id"]
        context["variant_hash"] = None if variant is None else variant["variant_model_hash"]
    return context


def _apply_job_result(action: str, result) -> None:
    session = _session()
    if action == "verify":
        run, nominal = result["baseline_run"], result["nominal_run"]
        validate_run(run)
        validate_run(nominal)
        expected = model_hash(session["preview_cfg"])
        if run["model_hash"] != expected or nominal["model_hash"] != expected:
            raise ValueError("Verification returned a result for a different workflow.")
        trace = trace_steps(run["result"], run["acts"], run["ttl"])
        session.update(baseline_run=run, nominal_run=nominal, trace=trace, trace_seen=not trace)
    elif action in {"coalition", "schedule", "monitor"}:
        key = {"coalition": "game_result", "schedule": "scheduler_result", "monitor": "monitor_result"}[action]
        session[key] = stamp_result(session["baseline_run"], result)
    elif action == "repairs":
        stamped = stamp_result(session["baseline_run"], result)
        repairs = [tuple(edge) for edge in stamped["repairs"]]
        session["repairs"] = repairs
        preferred = ("bind_B", "bind_A")
        if repairs:
            chosen = preferred if preferred in repairs else repairs[0]
            session["selected_edges"] = [chosen]
            st.session_state["gd_repair_choice"] = chosen
    elif action == "guided":
        outcome = stamp_result(session["baseline_run"], result)
        session["guided_result"] = outcome
        if outcome.get("found") and outcome.get("verified_safe_and_goal_preserving"):
            session["selected_edges"] = [tuple(edge) for edge in outcome["edges"]]
    elif action == "recheck":
        validate_repair_link(session["baseline_run"], result)
        if [tuple(edge) for edge in result["edges"]] != [tuple(edge) for edge in session["selected_edges"]]:
            raise ValueError("The completed recheck uses a different repair selection.")
        session["candidate_run"] = result
    elif action == "compare":
        after = session["candidate_run"]
        if (result.get("base_model_hash") != session["baseline_run"]["model_hash"]
                or result.get("model_hash") != after["model_hash"]):
            raise ValueError("The comparison belongs to different models.")
        session["comparison"] = result
    elif action == "experiment":
        variant = st.session_state.get("gd_experiment")
        if not variant or not matches_repair(variant, session["baseline_run"], session["candidate_run"]):
            raise ValueError("The experimental variant is no longer current.")
        from experiment_evidence import build_experiment_evidence
        proposed = dict(variant, run=result, error=None)
        report = build_experiment_evidence(session["baseline_run"], session["candidate_run"], proposed)
        trace = trace_steps(result["result"], result["acts"], result["ttl"])
        bundle = evidence_zip(report)
        accept_variant_result(variant, result)
        variant.update(trace=trace, trace_index=0, evidence=report, evidence_bytes=bundle,
                       result_context=_experiment_context(session, variant))
        st.session_state["gd_experiment_trace_index"] = 0
    else:
        raise ValueError(f"Unknown completed analysis: {action}")


def _consume_guided_terminal(snapshot: dict) -> None:
    record = st.session_state.get("gd_job")
    if record is None or record["job_id"] != snapshot.get("job_id"):
        return
    if snapshot["state"] == "running":
        return
    # Removing the recipient before accepting a result makes repeated fragment
    # delivery, cancellation and stale worker messages harmless.
    st.session_state.pop("gd_job", None)
    try:
        if record["context"] != _job_context(record["action"]):
            st.session_state["gd_job_notice"] = {"state": "cancelled", "message": "An outdated analysis was discarded."}
            return
        state = snapshot["state"]
        if state == "completed":
            _apply_job_result(record["action"], snapshot["result"])
            st.session_state["gd_job_notice"] = {
                "state": state, "message": f"Analysis completed in {snapshot['elapsed_s']:.2f} seconds."}
        else:
            messages = {
                "cancelled": "Analysis cancelled. No new verdict was produced.",
                "timed_out": "Analysis reached its time limit. No new verdict was produced; you can retry or increase the time limit.",
                "failed": f"Analysis failed: {snapshot.get('error') or 'Unknown worker error'}. No new verdict was produced.",
            }
            message = messages[state]
            st.session_state["gd_job_notice"] = {"state": state, "message": message}
            if record["action"] == "experiment":
                variant = st.session_state.get("gd_experiment")
                if variant:
                    variant["error"] = message
            else:
                _session()["error"] = message
    except Exception as exc:
        message = f"The completed result was not accepted: {exc}"
        variant = st.session_state.get("gd_experiment")
        if record["action"] == "experiment" and variant is not None:
            variant["error"] = message
        else:
            _session()["error"] = message
        st.session_state["gd_job_notice"] = {"state": "failed", "message": message}
    finally:
        dispose_job(record["job"])


def poll_guided_job() -> dict | None:
    """Poll once for tests or hosts; the live UI normally uses job_ui's fragment."""
    record = st.session_state.get("gd_job")
    if record is None:
        return None
    snapshot = poll_job(record["job"])
    if snapshot["state"] != "running":
        _consume_guided_terminal(snapshot)
    return snapshot


def _prepare_evidence() -> None:
    session = _session()
    run = _full_run(session)
    if run is None:
        raise ValueError("Run full verification before preparing evidence.")
    report = build_evidence(
        run, after=session["candidate_run"], game=session["game_result"],
        scheduler=session["scheduler_result"], monitor=session["monitor_result"],
        guided=session["guided_result"], comparison=session["comparison"],
        demo_context={"mode": "guided_demo", "tour_id": session["tour_id"],
                      "tour": get_tour(session["tour_id"]).label,
                      "visited_steps": list(session["visited"]),
                      "witness_replayed": session["trace_seen"],
                      "verified_repair": has_accepted_repair(session)},
    )
    session.update(evidence=report, evidence_bytes=evidence_zip(report), evidence_summary=run_summary(report))


def _perform(action: str) -> None:
    """Start an isolated worker; all solver results are committed by job ID."""
    session = _session()
    if action != "experiment":
        session["error"] = None
    try:
        if action == "evidence":
            if _job_active():
                raise ValueError("Wait for the current analysis or cancel it before preparing evidence.")
            _prepare_evidence()
            return
        cancel_guided_job()
        st.session_state.pop("gd_job_notice", None)
        if action == "verify":
            _clear_analyses(session)
            operation, payload = "verify_tour", {"source": session["source"]}
        else:
            run = _full_run(session)
            if run is None:
                raise ValueError("Run full verification before this operation.")
            if action != "experiment":
                _clear_evidence(session)
            if action == "coalition":
                session["game_result"] = None
                operation, payload = "game", {"run": run, "coalition": ["session-B"], "idle": "halt"}
            elif action == "schedule":
                session["scheduler_result"] = None
                operation, payload = "schedule", {"run": run}
            elif action == "monitor":
                session["monitor_result"] = None
                operation, payload = "monitor", {"run": run}
            elif action == "repairs":
                session.update(repairs=None, selected_edges=[])
                _clear_candidate(session)
                st.session_state.pop("gd_repair_choice", None)
                operation, payload = "one_edge_repairs", {"run": run}
            elif action == "guided":
                session.update(guided_result=None, selected_edges=[])
                _clear_candidate(session)
                operation, payload = "guided_repair", {"run": run, "max_edges": 12}
            elif action == "recheck":
                _clear_candidate(session)
                if not session["selected_edges"]:
                    raise ValueError("No accepted repair candidate is available to recheck.")
                method = "single-edge" if session["tour_id"] == "hermes" else "guided"
                operation, payload = "recheck", {"run": run, "edges": session["selected_edges"], "method": method}
            elif action == "compare":
                session["comparison"] = None
                if not has_accepted_repair(session):
                    raise ValueError("Independently recheck the selected repair before comparing it.")
                operation, payload = "comparison", {"run": run, "after": session["candidate_run"],
                                                    "include_monitor": True, "include_schedule": True}
            elif action == "experiment":
                variant = st.session_state.get("gd_experiment")
                if not has_accepted_repair(session) or not matches_repair(variant, run, session["candidate_run"]):
                    raise ValueError("Choose a change to the current checked repair first.")
                _clear_experiment_result(variant)
                operation, payload = "verify", {"source": variant["source"], "mode": "exhaustive"}
            else:
                raise ValueError(f"Unknown demo operation: {action}")
        timeout = float(st.session_state.get("analysis_timeout_s", 30))
        job = start_job(operation, payload, timeout_s=timeout)
        st.session_state["gd_job"] = {"job": job, "job_id": job.job_id, "action": action,
                                      "context": _job_context(action)}
    except Exception as exc:
        message = f"Operation could not be started: {exc}"
        if action == "experiment" and st.session_state.get("gd_experiment"):
            st.session_state["gd_experiment"]["error"] = message
        else:
            session["error"] = message


def _reset_experiment() -> None:
    for key in ("gd_experiment", "gd_experiment_edge", "gd_experiment_trace_index"):
        st.session_state.pop(key, None)


def _clear_experiment_result(variant: dict) -> None:
    variant.update(run=None, error=None, trace=[], trace_index=0, evidence=None,
                   evidence_bytes=None, result_context=None)
    st.session_state.pop("gd_experiment_trace_index", None)


def _experiment_context(session: dict, variant: dict) -> dict:
    return {
        "experiment_id": variant["experiment_id"],
        "base_model_hash": session["baseline_run"]["model_hash"],
        "accepted_model_hash": session["candidate_run"]["model_hash"],
        "variant_model_hash": variant["variant_model_hash"],
        "cfg_hash": model_hash(variant["cfg"]),
        "source_hash": model_hash(json.loads(variant["source"])),
        "removed_edge": list(variant["removed_edge"]),
    }


def _current_experiment_run(session: dict, variant: dict | None) -> dict | None:
    """Gate replay and downloads on the exact currently selected variant."""
    if (not has_accepted_repair(session) or not isinstance(variant, dict)
            or not matches_repair(variant, session["baseline_run"], session["candidate_run"])
            or variant.get("error")):
        return None
    checked = variant.get("run")
    if not isinstance(checked, dict):
        return None
    try:
        validate_run(checked)
        context = _experiment_context(session, variant)
    except (TypeError, ValueError, KeyError):
        return None
    if (checked["mode"] != "exhaustive" or checked["nominal"]
            or checked["bound"] != len(checked["acts"])
            or checked["model_hash"] != context["variant_model_hash"]
            or checked["model_hash"] != context["cfg_hash"]
            or checked["model_hash"] != context["source_hash"]
            or variant.get("result_context") != context):
        return None
    return checked


def _current_experiment_bundle(session: dict, variant: dict) -> bytes | None:
    checked = _current_experiment_run(session, variant)
    report = variant.get("evidence")
    if checked is None or not isinstance(report, dict) or not variant.get("evidence_bytes"):
        return None
    original, context = report.get("original"), report.get("experiment")
    if not isinstance(original, dict) or not isinstance(context, dict):
        return None
    if (report.get("artifact_kind") != "experiment"
            or context.get("experiment_id") != variant["experiment_id"]
            or original.get("model_hash") != checked["model_hash"]
            or original.get("input_hash") != checked["input_hash"]
            or context.get("variant_model_hash") != checked["model_hash"]
            or context.get("base_model_hash") != session["baseline_run"]["model_hash"]
            or context.get("accepted_model_hash") != session["candidate_run"]["model_hash"]
            or context.get("completion_not_checked") is not True
            or list(context.get("removed_edge", [])) != list(variant["removed_edge"])):
        return None
    return variant["evidence_bytes"]


def _set_experiment_trace_index(index: int) -> None:
    variant = st.session_state.get("gd_experiment")
    if _current_experiment_run(_session(), variant) is None:
        return
    variant["trace_index"] = max(0, min(len(variant["trace"]), int(index)))
    st.session_state["gd_experiment_trace_index"] = variant["trace_index"]


def _experiment_trace_slider_changed() -> None:
    # A reset in the same rerun may already have removed this slider.
    position = st.session_state.get("gd_experiment_trace_index")
    if position is not None:
        _set_experiment_trace_index(position)


def _choose_experiment_edge() -> None:
    record = st.session_state.get("gd_job")
    if record and record["action"] == "experiment":
        cancel_guided_job("Variant check cancelled because its selected prerequisite changed.")
    session = _session()
    if st.session_state.get("gd_experiment_edge") is None:
        _restore_checked_repair()
        return
    try:
        edge = tuple(st.session_state["gd_experiment_edge"])
        st.session_state["gd_experiment"] = make_variant(session["baseline_run"], session["candidate_run"], edge)
        st.session_state.pop("gd_experiment_trace_index", None)
    except Exception as exc:
        _reset_experiment()
        st.session_state["gd_job_notice"] = {"state": "failed", "message": f"Unable to create the experimental variant: {exc}"}


def _restore_checked_repair() -> None:
    record = st.session_state.get("gd_job")
    if record and record["action"] == "experiment":
        cancel_guided_job("Variant check cancelled; the checked repair remains selected.")
    _reset_experiment()
    st.session_state["gd_job_notice"] = {"state": "restored", "message": "Checked repair restored. Experimental results were discarded."}


def _render_experiment(session: dict) -> None:
    if not has_accepted_repair(session):
        return
    run, after = session["baseline_run"], session["candidate_run"]
    choices = added_prerequisites(run, after)
    if not choices:
        return
    with st.expander("Try a change · optional"):
        st.write("Remove one prerequisite actually added by the repair, then check the resulting model. The outcome comes from the verifier.")
        st.caption("This experiment is separate from the original model, accepted repair and evidence bundle.")
        record = st.session_state.get("gd_job")
        unavailable = bool(record and record["action"] != "experiment")
        variant = st.session_state.get("gd_experiment")
        if "gd_experiment_edge" not in st.session_state:
            st.session_state["gd_experiment_edge"] = variant["removed_edge"] if matches_repair(variant, run, after) else None
        st.selectbox("Added prerequisite to remove", options=[None, *choices], key="gd_experiment_edge",
                     format_func=lambda edge: "Choose a prerequisite" if edge is None else f"Remove {edge[0]} → {edge[1]}",
                     on_change=_choose_experiment_edge, disabled=unavailable)
        variant = st.session_state.get("gd_experiment")
        if not matches_repair(variant, run, after):
            return
        st.markdown(f"**Change:** remove `{variant['removed_edge'][0]} → {variant['removed_edge'][1]}` from the checked repair.")
        st.dataframe(variant["diff"], hide_index=True, width="stretch")
        commands = st.columns(2)
        commands[0].button("Recheck experimental variant", key="gd_experiment_verify", on_click=_perform,
                           args=("experiment",), disabled=_job_active(), type="primary", width="stretch")
        commands[1].button("Restore checked repair", key="gd_experiment_restore", on_click=_restore_checked_repair,
                           width="stretch")
        if variant.get("error"):
            st.warning(variant["error"])
        checked = _current_experiment_run(session, variant)
        if checked is not None:
            violation = checked["result"].violation
            if violation:
                st.warning(f"Experimental variant: violation found ({violation.kind}).")
            else:
                st.success("Experimental variant: no reachable violation in the full finite model.")
            st.dataframe(comparison_rows(after, variant), hide_index=True, width="stretch")
            st.caption(_scope(checked) + " · Experimental safety check; completion was not rechecked.")
            downloads = st.columns(2)
            with downloads[0]:
                st.download_button("Download experimental model",
                    data=json.dumps(checked["cfg"], indent=2, ensure_ascii=False) + "\n",
                    file_name=f"tapguard_{session['tour_id']}_experimental_variant.json",
                    mime="application/json", key="gd_download_experimental_model", on_click="ignore", width="stretch")
            bundle = _current_experiment_bundle(session, variant)
            if bundle is not None:
                with downloads[1]:
                    st.download_button("Download experiment evidence", data=bundle,
                        file_name=f"tapguard_{session['tour_id']}_experiment_evidence.zip",
                        mime="application/zip", key="gd_download_experiment_evidence", on_click="ignore", width="stretch")
            else:
                st.caption("Matching experiment evidence is unavailable. Recheck the variant before exporting it.")
            st.caption("These downloads describe the experimental variant only. The accepted repair bundle is unchanged.")
            _render_experiment_witness(variant, checked)
        elif variant.get("run") is not None:
            st.warning("This experimental result is no longer current. Recheck the selected variant to enable replay and downloads.")
        else:
            st.caption("The variant has not completed a full check. No safety verdict is assumed.")


def _render_experiment_witness(variant: dict, checked: dict) -> None:
    st.markdown("#### Experimental counterexample")
    if checked["result"].violation is None:
        st.info("The full check returned no counterexample. There is no violation trace to replay.")
        return
    trace = variant.get("trace", [])
    if not trace:
        st.warning("The returned violation has no action events to replay.")
        st.write(checked["result"].violation.message)
        return
    position = variant.get("trace_index", 0)
    controls = st.columns([1, 1, 1.4])
    controls[0].button("Previous experimental event", key="gd_experiment_previous_event",
                       on_click=_set_experiment_trace_index, args=(position - 1,),
                       disabled=position == 0, width="stretch")
    controls[1].button("Next experimental event", key="gd_experiment_next_event",
                       on_click=_set_experiment_trace_index, args=(position + 1,),
                       disabled=position == len(trace), width="stretch")
    controls[2].caption(f"Experimental event {position} of {len(trace)} · The main tour is unchanged.")
    if "gd_experiment_trace_index" not in st.session_state:
        st.session_state["gd_experiment_trace_index"] = position
    st.slider("Experimental witness position", min_value=0, max_value=len(trace),
              key="gd_experiment_trace_index", on_change=_experiment_trace_slider_changed)
    explanation = witness_explanation(checked["acts"], trace, position, checked["ttl"])
    graph_column, explanation_column = st.columns([1.05, 1], gap="medium")
    with graph_column:
        st.graphviz_chart(graph_dot(checked["cfg"], trace=trace, focus=position),
                          width="stretch", height=360 if len(checked["acts"]) > 6 else 320)
    with explanation_column:
        st.markdown(f"**{explanation['title']}**")
        st.write(explanation["summary"])
        if explanation.get("changes"):
            st.dataframe(explanation["changes"], hide_index=True, width="stretch",
                         height=min(250, 38 + 35 * len(explanation["changes"])))
        st.caption(explanation["scope"])
    st.caption("This is the variant's returned safety witness. Variant completion and coalition forceability were not checked.")


def _scope(run: dict) -> str:
    if run.get("nominal"):
        return f"Listed order only · {run['bound']}/{len(run['acts'])} actions"
    result = run["result"]
    scope = "states examined to first violation" if result.violation else "states examined in full check"
    return f"Full action bound {run['bound']}/{len(run['acts'])} · {result.explored_states} {scope}"


def _action_button(label: str, action: str, *, primary: bool = True, disabled: bool = False) -> None:
    st.button(label, key=f"gd_action_{action}", on_click=_perform, args=(action,),
              type="primary" if primary else "secondary", disabled=disabled or _job_active())


def _render_workflow(session: dict) -> None:
    cfg, actions = session["preview_cfg"], session["preview_actions"]
    st.graphviz_chart(graph_dot(cfg), width="stretch", height=360 if len(actions) > 6 else 320)
    st.caption(f"{len(actions)} actions · {len({action.actor for action in actions})} actors · Arrows are required prerequisites.")
    if session["tour_id"] == "hermes":
        st.info("Session A originates the critical call. Session B can write the same approval route. The two prerequisites of dangerous_A do not order bind_B.")
        st.caption("Retrospective formal model; not a verification of the Hermes implementation.")
    else:
        st.info("This E7b case contains model delays and time-sensitive permissions. Its concrete results will be computed during the tour.")
    with st.expander("Inspect actions and prerequisites"):
        st.dataframe([{"Action": a.name, "Actor": a.actor, "Type": a.kind,
                       "Delay": a.delay, "Requires": ", ".join(a.requires) or "None"} for a in actions],
                     hide_index=True, width="stretch")
    with st.expander("Inspect the input model"):
        st.code(session["source"], language="json")


def _render_verification(session: dict) -> None:
    _action_button("Verify full model and listed order", "verify")
    run = session["baseline_run"]
    if run is None:
        st.info("Run verification to obtain the live result. Navigation alone does not start the engine.")
        return
    nominal = session["nominal_run"]
    left, right = st.columns(2)
    with left:
        st.markdown("**Listed order**")
        st.markdown(verdict_html(nominal["result"], full=True, nominal=True), unsafe_allow_html=True)
        st.caption(_scope(nominal))
    with right:
        st.markdown("**All permitted interleavings**")
        st.markdown(verdict_html(run["result"], full=True, nominal=False), unsafe_allow_html=True)
        st.caption(_scope(run))
    if run["result"].violation is None:
        st.info("This execution of the checker returned no violation. The tour will show that actual outcome and will not invent a counterexample.")
    elif nominal["result"].violation is None:
        st.markdown("The listed order has no violation, but another permitted interleaving does. Continue to the actual counterexample.")
    else:
        st.markdown("The checker found a violation in the listed order as well as in the full exploration. Inspect the returned counterexample.")
    with st.expander("Solver details"):
        st.json({"explored_states": run["result"].explored_states,
                 "model_hash": run["model_hash"], "approval_ttl": run["ttl"],
                 "full_action_bound": run["bound"]})


def _render_witness(session: dict) -> None:
    run, trace = session["baseline_run"], session["trace"]
    if run["result"].violation is None:
        st.info("No counterexample was returned for this model. There is no unsafe execution to replay.")
        return
    if not trace:
        st.warning("The engine reports a violation in the initial state. There are no action events to replay.")
        st.write(run["result"].violation.message)
        return
    position = session["trace_index"]
    controls = st.columns([1, 1, 2])
    controls[0].button("Previous event", key="gd_previous_event", on_click=_set_trace_index,
                       args=(position - 1,), disabled=position == 0, width="stretch")
    controls[1].button("Next event", key="gd_next_event", on_click=_set_trace_index,
                       args=(position + 1,), disabled=position == len(trace), width="stretch")
    controls[2].caption(f"Event {position} of {len(trace)} · These controls replay events, not tour steps.")
    if "gd_trace_index" not in st.session_state:
        st.session_state["gd_trace_index"] = position
    st.slider("Witness position", min_value=0, max_value=len(trace), key="gd_trace_index",
              on_change=_trace_slider_changed)
    explanation = witness_explanation(run["acts"], trace, position, run["ttl"])
    graph_column, explanation_column = st.columns([1.05, 1], gap="medium")
    with graph_column:
        st.graphviz_chart(graph_dot(run["cfg"], trace=trace, focus=position),
                          width="stretch", height=360 if len(run["acts"]) > 6 else 320)
    with explanation_column:
        st.markdown(f"### {explanation['title']}")
        st.write(explanation["summary"])
        if explanation.get("changes"):
            st.dataframe(explanation["changes"], hide_index=True, width="stretch",
                         height=min(250, 38 + 35 * len(explanation["changes"])))
        st.caption(explanation["scope"])
    with st.expander("Execution timeline and full state details"):
        st.dataframe([{"Event": r["step"], "Action": r["action"], "Actor": r["agent"],
                       "Time": r["time"], "Violation": r["violation"] or "None"} for r in trace],
                     hide_index=True, width="stretch")
        st.json(explanation["details"])
    if not session["trace_seen"]:
        st.caption("Reach the final witness event to unlock the next tour step.")


def _render_coalition(session: dict) -> None:
    st.markdown("**Controlled coalition:** session-B")
    st.caption("Progress game · Coalition bursts · Irreversible idle (halt)")
    _action_button("Analyse session-B coalition", "coalition")
    result = session["game_result"]
    if result is None:
        st.info("A reachable counterexample does not by itself establish forceability. Run the game solver.")
        return
    if result["forceable"]:
        st.error("The coalition can force a violation under these game semantics.")
    else:
        st.success("The coalition cannot force a violation under these game semantics.")
    st.caption(f"{result['semantics']} · {result['game_nodes']} game nodes")
    st.write(result["note"])
    with st.expander("Game details and representative play"):
        st.json({"coalition": result["coalition"], "game_nodes": result["game_nodes"],
                 "winning_strategy_decisions": result["winning_strategy_decisions"],
                 "orchestrator_strategy_decisions": result["orchestrator_strategy_decisions"]})
        st.code(" → ".join(result["representative_play"]) or "No representative winning play", language="text")


def _render_schedule(session: dict) -> None:
    left, right = st.columns(2)
    with left:
        _action_button("Run super-step schedule", "schedule")
        result = session["scheduler_result"]
        if result is not None:
            st.markdown(f"**Schedule violation:** {result['violation'] or 'None observed'}")
            st.markdown(f"**Completion:** {'All actions completed' if result['complete'] else 'Not all actions completed'}")
            st.dataframe(table_for_bsp(result), hide_index=True, width="stretch")
        st.caption("One E3 super-step model · Not a live framework execution or an all-interleavings safety proof.")
    with right:
        _action_button("Calculate monitor refusal", "monitor")
        result = session["monitor_result"]
        if result is not None:
            st.metric("Refusal probability", f"{100 * result['abort_probability']:.2f}%")
            st.metric("Refusal after an earlier effect", f"{100 * result['partial_after_effect_probability']:.2f}%")
        st.caption("Exact finite-model calculation · Uniform choice among enabled actions.")
        st.write("A pre-effect monitor refuses the first unsafe effect. Refusal measures unavailable completion, not an unsafe effect escaping the monitor.")
    if not (session["scheduler_result"] is not None and session["monitor_result"] is not None):
        st.caption("Calculate both results to continue; the full verification result remains the reference.")


def _render_repair(session: dict) -> None:
    run = session["baseline_run"]
    if run["result"].violation is None:
        st.info("The current full check found no violation. Repair search may return no change or report that no repair is needed; results are not forced to match the tour narrative.")
    if session["tour_id"] == "hermes":
        _action_button("Find goal-preserving one-edge repairs", "repairs")
        repairs = session["repairs"]
        if repairs is None:
            st.caption("Candidates come from the canonical engine and retain the original all-actions goal.")
            return
        if not repairs:
            st.warning("No goal-preserving one-edge repair was found. You can inspect this outcome and export the available evidence, but it is not a completed repair.")
            return
        st.success(f"{len(repairs)} goal-preserving candidate(s) returned by the engine.")
        if "gd_repair_choice" not in st.session_state:
            st.session_state["gd_repair_choice"] = session["selected_edges"][0] if session["selected_edges"] else repairs[0]
        st.selectbox("Additional prerequisite", options=repairs, key="gd_repair_choice",
                     format_func=lambda edge: f"Run {edge[0]} before {edge[1]}", on_change=_select_repair)
        if session["selected_edges"] == [("bind_B", "bind_A")]:
            st.write("This returned candidate orders B's observation before A's trusted route observation.")
        st.graphviz_chart(graph_dot(run["cfg"], extra_edges=session["selected_edges"]),
                          width="stretch", height=360 if len(run["acts"]) > 6 else 320)
    else:
        st.caption("E7b counterexample-guided heuristic · Returned edge count is an upper bound, not a proven minimum.")
        _action_button("Search guided ordering repair", "guided")
        outcome = session["guided_result"]
        if outcome is None:
            return
        if not outcome.get("found") or not outcome.get("verified_safe_and_goal_preserving"):
            st.warning(outcome.get("reason", "No accepted safety-and-completion repair was returned."))
            with st.expander("Search outcome"):
                st.json(outcome)
            return
        st.success(f"The procedure returned {len(session['selected_edges'])} checked added prerequisite(s).")
        st.dataframe([{"Before": x, "After": y} for x, y in session["selected_edges"]],
                     hide_index=True, width="stretch")
        st.graphviz_chart(graph_dot(run["cfg"], extra_edges=session["selected_edges"]),
                          width="stretch", height=360 if len(run["acts"]) > 6 else 320)
        with st.expander("Why were these edges considered?"):
            rounds = outcome.get("search_rounds", [])
            for index, row in enumerate(rounds, 1):
                st.markdown(f"**Search round {index}:** `{' → '.join(row['edge'])}`")
                st.caption("Bad prefix blocked in that round; the deletion pass can later remove redundant edges.")
                st.code(" → ".join(row["bad_prefix"]), language="text")
    st.caption("Next, construct a separate repaired model and independently recheck safety and full completion.")


def _comparison_table(session: dict) -> list[dict]:
    run, after = session["baseline_run"], session["candidate_run"]
    rows = [
        {"Property": "Reachable policy violation", "Original model": run["result"].violation.kind if run["result"].violation else "None in full check", "Repaired model": "None in full check"},
        {"Property": "Every maximal run completes", "Original model": "Not separately checked here", "Repaired model": "Verified"},
        {"Property": "Added prerequisites", "Original model": "0", "Repaired model": str(len(after["edges"]))},
        {"Property": "Critical path (model time)", "Original model": str(after["critical_path_before"]), "Repaired model": str(after["critical_path_after"])},
    ]
    comparison = session.get("comparison")
    if comparison:
        pair = comparison.get("monitor")
        if pair:
            rows.append({"Property": "Monitor refusal · uniform enabled actions",
                         "Original model": f"{100 * pair['before']['abort_probability']:.2f}%",
                         "Repaired model": f"{100 * pair['after']['abort_probability']:.2f}%"})
        pair = comparison.get("scheduler")
        if pair:
            rows.append({"Property": "E3 schedule violation", "Original model": pair['before']['violation'] or "None observed",
                         "Repaired model": pair['after']['violation'] or "None observed"})
    return rows


def _render_recheck(session: dict) -> None:
    if not session["selected_edges"]:
        st.warning("There is no accepted repair candidate to recheck. Continue to evidence to inspect the actual search outcome or return to repair search.")
        return
    st.markdown("**Selected prerequisites:** " + ", ".join(f"`{x} → {y}`" for x, y in session["selected_edges"]))
    _action_button("Recheck safety and completion", "recheck")
    if not has_accepted_repair(session):
        st.info("The independent recheck must succeed before this repair is accepted.")
        return
    after = session["candidate_run"]
    st.success("Verified repaired model · No reachable violation and every maximal run completes all actions.")
    st.caption(_scope(after))
    st.dataframe(_comparison_table(session), hide_index=True, width="stretch")
    before_cost = after["critical_path_before"]
    if before_cost:
        st.write(f"Critical path change: **{100 * after['relative_cost']:+.1f}%** in model time.")
    else:
        st.caption("The original critical path is zero; a percentage increase is not a meaningful cost comparison.")
    st.caption("Critical path is a model quantity, not measured deployment latency. Explored-state counts are solver work, not a security score.")
    if session["tour_id"] == "e7b":
        _action_button("Calculate before-and-after tradeoffs", "compare", primary=False)
        if not _current_comparison(session):
            st.caption("Calculate the schedule and monitor comparison to unlock the evidence step.")
    with st.expander("Solver details and repaired prerequisites"):
        st.json({"original_explored_states": session["baseline_run"]["result"].explored_states,
                 "repaired_explored_states": after["result"].explored_states,
                 "completion_verified": after["completion_verified"],
                 "added_edges": after["edges"], "model_hash": after["model_hash"]})
    if session["tour_id"] == "hermes":
        st.caption("This repairs the TAPGuard formal model. No Hermes implementation source is patched.")
    _render_experiment(session)


def _render_run_summary(session: dict, on_check_evidence: Callable[[], None] | None) -> None:
    summary = build_demo_summary(session)
    st.markdown(f"### {summary['title']}")
    columns = st.columns(3, gap="small")
    for column, answer in zip(columns, summary["answers"]):
        with column:
            with st.container(border=True):
                st.markdown(f"**{answer['question']}**")
                st.write(answer["answer"])
                for detail in answer["details"]:
                    st.caption(detail)
                st.caption(answer["scope"])
    st.caption(summary["scope"])
    if on_check_evidence is not None:
        st.button("Open evidence checker", key="gd_check_evidence", on_click=on_check_evidence)


def _render_evidence(session: dict, on_open_model: Callable[[str, str], None],
                     on_check_evidence: Callable[[], None] | None = None) -> None:
    if session["finished"] and can_finish(session):
        st.success("Demo completed. The conclusions below come from this session's checked results.")
        _render_run_summary(session, on_check_evidence)
    _action_button("Prepare evidence bundle", "evidence")
    if session["evidence"] is None:
        st.caption("The bundle is prepared from this session's actual stored results, without rerunning any analysis.")
        return
    name = f"tapguard_{session['tour_id']}_guided_evidence.zip"
    st.success("Evidence ready for download.")
    st.caption(f"To reproduce this tour, download {name} and upload it in Evidence checker.")
    bundle, original, repaired = st.columns(3)
    with bundle:
        st.download_button("Download evidence bundle", data=session["evidence_bytes"], file_name=name,
                           mime="application/zip", key="gd_download_evidence", on_click="ignore",
                           type="primary", width="stretch")
    with original:
        st.download_button("Download original model", data=session["source"], file_name=f"tapguard_{session['tour_id']}_original.json",
                           mime="application/json", key="gd_download_original", on_click="ignore", width="stretch")
    if has_accepted_repair(session):
        source = json.dumps(session["candidate_run"]["cfg"], indent=2, ensure_ascii=False) + "\n"
        with repaired:
            st.download_button("Download repaired model", data=source, file_name=f"tapguard_{session['tour_id']}_repaired.json",
                               mime="application/json", key="gd_download_repaired", on_click="ignore", width="stretch")
        st.button("Open repaired copy in Studio", key="gd_open_model", on_click=on_open_model,
                  args=(source, f"Guided Demo · {get_tour(session['tour_id']).label} · repaired copy"))
    else:
        st.warning("Evidence is available, but no independently accepted repair completes this tour. You may return to search or exit to Studio.")
    with st.expander("Inspect evidence summary and model identities"):
        st.text(session["evidence_summary"])
    _render_experiment(session)


def _blocked_hint(session: dict) -> str:
    step = session["step_id"]
    return {
        "verification": "Run the full verification to continue.",
        "schedule": "Calculate both the super-step schedule and monitor refusal.",
        "counterexample": "Replay the final witness event to continue.",
        "coalition": "Run the coalition analysis; either solver outcome is valid.",
        "repair": "Complete repair search to continue; inspect any reported failure.",
        "recheck": "Recheck the selected repair and, for E7b, calculate its before-and-after tradeoffs.",
        "evidence": "Prepare evidence from an independently accepted repair to finish this tour.",
    }.get(step, "Complete the current step to continue.")


def render_guided_demo(*, on_exit: Callable[[], None], on_open_model: Callable[[str, str], None],
                       on_check_evidence: Callable[[], None] | None = None) -> None:
    """Render one live tour. Callbacks are supplied by the normal Studio shell."""
    if SESSION_KEY not in st.session_state:
        st.session_state[SESSION_KEY] = new_session()
    elif st.session_state[SESSION_KEY].get("version") != SESSION_VERSION:
        _restart(st.session_state[SESSION_KEY].get("tour_id", "hermes"))
    session = _session()
    tour = get_tour(session["tour_id"])
    if "gd_tour_id" not in st.session_state:
        st.session_state["gd_tour_id"] = tour.id
    st.markdown('<div class="tg-section-eyebrow">TAPGuard / Guided Demo</div>', unsafe_allow_html=True)
    top = st.columns([3, 1, 1])
    with top[0]:
        st.selectbox("Guided tour", options=list(TOURS), key="gd_tour_id",
                     format_func=lambda tour_id: TOURS[tour_id].label, on_change=_change_tour)
    top[1].button("Restart tour", key="gd_restart", on_click=_restart, width="stretch")
    top[2].button("Exit to Studio", key="gd_exit", on_click=on_exit, width="stretch")
    st.caption("Live TAPGuard engine · Separate demo session · Your Studio workspace is preserved.")
    navigation, main = st.columns([1.05, 3.6], gap="large")
    ids = [step.id for step in tour.steps]
    current = ids.index(session["step_id"])
    with navigation:
        st.markdown("### Tour steps")
        for index, step in enumerate(tour.steps):
            st.button(f"{index + 1}. {step.label}", key=f"gd_step_{step.id}",
                      on_click=_navigate, args=(step.id,), disabled=not can_enter(session, step.id),
                      type="primary" if step.id == session["step_id"] else "secondary",
                      width="stretch")
        st.markdown("**Questions to answer**")
        for question in tour.questions:
            st.caption(question)
    with main:
        step = tour.steps[current]
        st.markdown(f'<div class="tg-section-eyebrow">Step {current + 1} of {len(tour.steps)}</div>', unsafe_allow_html=True)
        st.markdown(f"## {step.title}")
        st.write(step.prompt)
        pending = st.session_state.get("gd_job")
        if pending:
            render_job(pending["job"], _consume_guided_terminal)
        notice = st.session_state.get("gd_job_notice")
        if notice and not pending:
            st.caption(notice["message"])
        if session["error"]:
            st.error(session["error"])
            st.caption("The step has not advanced. Retry the operation or return to a previous step.")
        renderers = {"workflow": _render_workflow, "verification": _render_verification,
                     "counterexample": _render_witness, "coalition": _render_coalition,
                     "schedule": _render_schedule, "repair": _render_repair, "recheck": _render_recheck}
        if step.id == "evidence":
            _render_evidence(session, on_open_model, on_check_evidence)
        else:
            renderers[step.id](session)
        st.divider()
        footer = st.columns([1, 2])
        footer[0].button("Previous step", key="gd_previous_step", on_click=_navigate,
                         args=(ids[max(0, current - 1)],), disabled=current == 0)
        label = "Finish demo" if current == len(ids) - 1 else f"Next step: {tour.steps[current + 1].label}"
        footer[1].button(label, key="gd_next_step", on_click=_next, disabled=not can_next(session),
                         type="primary", width="stretch")
        if not can_next(session) and not session["finished"]:
            st.caption(_blocked_hint(session))
        st.caption("Formal model only. No LLM or agent service is executed; a model-level result is not a proof of an upstream framework implementation.")
