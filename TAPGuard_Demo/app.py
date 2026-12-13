"""TAPGuard Studio 4.3: live, model-grounded analysis and guided demonstrations.

All scientific results come from the preserved TAPGuard R7 engine or the
explicitly labelled E2/E3/E7b model analyses. Views do not invent verdicts.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import streamlit as st

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from adapter import PRESETS, parse_and_load, read_preset, replay_state, trace_steps
from evidence import build_evidence, evidence_zip, run_summary
from experimental_extensions import table_for_bsp
from explain import witness_explanation
from jobs import cancel_job, dispose_job, poll_job, start_job
from job_ui import render_job
from ui_graph import graph_dot
from ui_style import CSS, PRESENTATION_CSS, e, scope_html, verdict_html
from version import STUDIO_VERSION

st.set_page_config(page_title=f"TAPGuard Studio {STUDIO_VERSION}", page_icon="🛡️",
                   layout="wide", initial_sidebar_state="expanded")
st.markdown(CSS, unsafe_allow_html=True)

PAGES = ["Workbench", "Schedule lab", "Witness", "Adversaries", "Repair", "Evidence"]
PAGE_LABELS = {"Workbench": "Overview", "Schedule lab": "Schedule", "Witness": "Counterexample",
               "Adversaries": "Coalitions", "Repair": "Repair", "Evidence": "Export"}
MODE_LABELS = {"exhaustive": "Exhaustive finite-model check",
               "bounded": "Bounded interleaving check", "nominal": "Listed-order check"}
ANALYSIS_KEYS = ("run", "game_result", "minimal_result", "repairs", "after_result",
                 "repair_choice", "replay_step", "scheduler_result", "monitor_result",
                 "guided_result", "comparison_result", "hermes_comparison", "error", "analysis_notice")
STUDIO_KEYS = ANALYSIS_KEYS + ("scenario_text", "source_label", "origin_preset", "example_choice",
    "page", "analysis_mode", "bound", "presentation_mode", "idle", "coalition", "repair_mode")
JOB_TARGETS = {
    "verify": "run", "compare_hermes": "hermes_comparison", "schedule": "scheduler_result",
    "monitor": "monitor_result", "game": "game_result", "minimal_coalitions": "minimal_result",
    "one_edge_repairs": "repairs", "guided_repair": "guided_result", "recheck": "after_result",
    "comparison": "comparison_result",
}
SCENARIO_DESCRIPTIONS = {
    "Hermes · shared route (unsafe)": "Two sessions share an approval route. A legal interleaving can expose untrusted provenance.",
    "Hermes · isolated routes (repaired)": "A separate retrospective model with isolated routes for the two sessions.",
    "Guided repair · E7b workflow 7": "Nine actions illustrate multi-edge ordering repair and its concurrency cost.",
    "Scheduling · approval expiry": "A permitted interleaving delays a commit beyond the approval validity window.",
    "Safe purchase": "A small finite workflow with no reachable policy violation under a full check.",
}


def heading(eyebrow: str, title: str, description: str = "") -> None:
    st.markdown(f'<div class="tg-section-eyebrow">{e(eyebrow)}</div>'
                f'<div class="tg-section-title">{e(title)}</div>', unsafe_allow_html=True)
    if description:
        st.markdown(f'<div class="tg-subtext" style="margin-bottom:16px">{e(description)}</div>',
                    unsafe_allow_html=True)


def studio_busy() -> bool:
    return "studio_job" in st.session_state


def cancel_studio_job() -> None:
    job = st.session_state.pop("studio_job", None)
    st.session_state.pop("studio_job_context", None)
    st.session_state["studio_generation"] = st.session_state.get("studio_generation", 0) + 1
    if job is not None:
        cancel_job(job)
        dispose_job(job)


def clear_repair_outputs() -> None:
    st.session_state.pop("after_result", None)
    st.session_state.pop("comparison_result", None)


def finish_studio_job(snapshot: dict) -> None:
    job = st.session_state.get("studio_job")
    context = st.session_state.get("studio_job_context", {})
    if job is None or snapshot["job_id"] != context.get("job_id"):
        return
    current = (context.get("generation") == st.session_state.get("studio_generation", 0)
               and st.session_state.get("workspace_mode", "Studio") == "Studio")
    st.session_state.pop("studio_job", None)
    st.session_state.pop("studio_job_context", None)
    dispose_job(job)
    if not current:
        return
    state = snapshot["state"]
    if state != "completed":
        if state == "failed":
            st.session_state["error"] = f"Analysis could not be completed: {snapshot.get('error', 'Worker failed.')}"
        else:
            detail = "Time limit reached." if state == "timed_out" else "Cancelled."
            st.session_state["analysis_notice"] = f"Analysis interrupted — no verdict. {detail} Your model is preserved."
        return
    operation = context["operation"]
    result = snapshot["result"]
    if operation in {"one_edge_repairs", "guided_repair"}:
        clear_repair_outputs()
        if operation == "one_edge_repairs":
            st.session_state.pop("repair_choice", None)
            result = tuple(tuple(edge) for edge in result["repairs"])
    elif operation == "recheck":
        st.session_state.pop("comparison_result", None)
    st.session_state[JOB_TARGETS[operation]] = result
    st.session_state.pop("error", None)
    st.session_state.pop("analysis_notice", None)
    if operation == "verify":
        st.session_state["page"] = "Workbench"


def collect_studio_job() -> None:
    job = st.session_state.get("studio_job")
    if job is not None:
        snapshot = poll_job(job)
        if snapshot["state"] != "running":
            finish_studio_job(snapshot)


def submit_studio(operation: str, payload: dict, *, rerun: bool = True) -> None:
    if studio_busy():
        return
    st.session_state.pop("error", None)
    st.session_state.pop("analysis_notice", None)
    st.session_state.pop(JOB_TARGETS[operation], None)
    if operation in {"one_edge_repairs", "guided_repair", "recheck"}:
        clear_repair_outputs()
    try:
        job = start_job(operation, payload, timeout_s=float(st.session_state.get("analysis_timeout_s", 30)))
        st.session_state["studio_job"] = job
        st.session_state["studio_job_context"] = {
            "job_id": job.job_id, "operation": operation,
            "generation": st.session_state.get("studio_generation", 0),
        }
    except Exception as exc:
        st.session_state["error"] = f"Analysis could not be started: {exc}"
    if rerun:
        st.rerun()


def clear_analysis() -> None:
    cancel_studio_job()
    for key in ANALYSIS_KEYS:
        st.session_state.pop(key, None)


def set_model(source: str, label: str, origin: str | None = None) -> None:
    parse_and_load(source)
    clear_analysis()
    st.session_state.update(scenario_text=source, source_label=label,
                            origin_preset=origin, page="Workbench")


def load_example() -> None:
    label = st.session_state["example_choice"]
    try:
        set_model(read_preset(label), label, label)
    except Exception as exc:
        st.session_state["error"] = f"Could not load the example: {exc}"


def reload_example() -> None:
    label = st.session_state.get("origin_preset")
    if label:
        set_model(read_preset(label), label, label)


def use_upload() -> None:
    uploaded = st.session_state.get("model_upload")
    if uploaded is None:
        return
    try:
        raw = uploaded.getvalue()
        parse_and_load(raw)
        set_model(raw.decode("utf-8"), f"Imported model · {uploaded.name}")
    except Exception as exc:
        st.session_state["error"] = f"Unable to import model: {exc}"


def edited_model() -> None:
    clear_analysis()
    st.session_state["source_label"] = "Edited JSON model"
    st.session_state["page"] = "Workbench"


def change_settings() -> None:
    clear_analysis()
    st.session_state["page"] = "Workbench"


def change_game_semantics() -> None:
    cancel_studio_job()
    st.session_state.pop("game_result", None)
    st.session_state.pop("minimal_result", None)


def change_coalition() -> None:
    cancel_studio_job()
    st.session_state.pop("game_result", None)


def change_repair_selection() -> None:
    cancel_studio_job()
    clear_repair_outputs()


def go(page: str) -> None:
    st.session_state["page"] = page


def perform_verification() -> None:
    source = st.session_state["scenario_text"]
    mode = st.session_state.get("analysis_mode", "exhaustive")
    bound = int(st.session_state.get("bound", 1)) if mode == "bounded" else None
    clear_analysis()
    st.session_state["page"] = "Workbench"
    submit_studio("verify", {"source": source, "mode": mode, "bound": bound}, rerun=False)


def toggle_presentation() -> None:
    st.session_state["presentation_mode"] = not st.session_state.get("presentation_mode", False)


def switch_workspace() -> None:
    mode = st.session_state["workspace_mode"]
    previous = st.session_state.get("previous_workspace_mode", "Studio")
    if mode == previous:
        return
    if previous == "Studio":
        cancel_studio_job()
        st.session_state["studio_snapshot"] = {
            key: copy.deepcopy(st.session_state[key]) for key in STUDIO_KEYS if key in st.session_state}
    elif previous == "Guided Demo":
        from guided_demo import cancel_guided_job
        cancel_guided_job()
    elif previous == "Evidence checker":
        from evidence_checker import cancel_evidence_job
        cancel_evidence_job("Reproduction stopped when leaving Evidence checker. The loaded evidence is preserved.")
    if mode == "Studio":
        saved = st.session_state.pop("studio_snapshot", None)
        if saved is not None:
            for key in STUDIO_KEYS:
                st.session_state.pop(key, None)
            st.session_state.update(saved)
    st.session_state["previous_workspace_mode"] = mode


def exit_guided() -> None:
    st.session_state["workspace_mode"] = "Studio"
    switch_workspace()


def open_evidence_checker() -> None:
    st.session_state["workspace_mode"] = "Evidence checker"
    switch_workspace()


def open_model_in_studio(source: str, label: str = "Repaired model") -> None:
    # Executed as a widget callback before the editor is instantiated.
    if st.session_state.get("workspace_mode", "Studio") != "Studio":
        exit_guided()
    set_model(source, label)
    st.session_state["analysis_mode"] = "exhaustive"


def open_patched_scenario() -> None:
    after = st.session_state.get("after_result")
    if after:
        open_model_in_studio(json.dumps(after["cfg"], indent=2) + "\n", "Repaired model · new working copy")


def step_change(delta: int, max_step: int) -> None:
    st.session_state["replay_step"] = max(0, min(max_step, int(st.session_state.get("replay_step", 0)) + delta))


def scope_text(run: dict) -> str:
    n = len(run["acts"])
    if run["nominal"]:
        return f"Listed-order check · {run['bound']}/{n} actions · Formal model only"
    if run["bound"] < n:
        return f"Bounded interleaving check · {run['bound']}/{n} actions · Formal model only"
    return f"Full finite-model check · {n}/{n} actions · Formal model only"


def scope_line(text: str) -> None:
    st.markdown(scope_html("Scope", *text.split(" · ")), unsafe_allow_html=True)


def preview_graph(cfg: dict, trace: list[dict] | None = None, focus: int | None = None,
                  extra_edge: tuple[str, str] | None = None,
                  extra_edges: list[tuple[str, str]] | None = None) -> None:
    st.graphviz_chart(graph_dot(cfg, trace=trace, focus=focus, extra_edge=extra_edge,
                                extra_edges=extra_edges), width="stretch", height=360)
    st.caption("Arrows are prerequisites. Highlighted nodes show replay progress; dashed teal arrows are added ordering constraints.")


def sidebar_setup() -> None:
    with st.sidebar:
        st.markdown('<div class="tg-brand"><div class="tg-logo">T</div><div>'
                    '<div class="tg-brandtext">TAPGuard Studio</div>'
                    f'<div class="tg-brandsub">Multi-agent verification · {e(STUDIO_VERSION)}</div></div></div>', unsafe_allow_html=True)
        st.selectbox("Load an example", list(PRESETS), key="example_choice")
        st.button("Load selected example", on_click=load_example, width="stretch", key="load_example")
        st.markdown('<div class="tg-section-eyebrow">Current model</div>', unsafe_allow_html=True)
        label = st.session_state.get("source_label", "Workflow")
        st.markdown(f'<div class="tg-side-note"><strong>{e(label)}</strong>'
                    f'<div>{e(SCENARIO_DESCRIPTIONS.get(label, "The JSON currently open in the editor."))}</div></div>', unsafe_allow_html=True)
        if st.session_state.get("origin_preset") and label != st.session_state["origin_preset"]:
            st.button("Reload original example", on_click=reload_example, width="stretch")
        st.button("Run verification", type="primary", on_click=perform_verification,
                  width="stretch", key="sidebar_verify", disabled=studio_busy())
        st.caption(MODE_LABELS[st.session_state["analysis_mode"]])
        st.toggle("Presentation view", key="presentation_mode")
        with st.expander("Analysis settings & JSON", expanded=False):
            st.radio("Analysis mode", list(MODE_LABELS), key="analysis_mode", format_func=MODE_LABELS.get,
                     on_change=change_settings)
            try:
                count = max(1, min(60, len(json.loads(st.session_state["scenario_text"]).get("actions", []))))
            except Exception:
                count = 1
            if st.session_state["analysis_mode"] == "bounded":
                if count == 1:
                    st.session_state["bound"] = 1
                    st.caption("The model contains one action.")
                else:
                    st.session_state["bound"] = min(max(1, int(st.session_state.get("bound", count))), count)
                    st.slider("Action bound", 1, count, key="bound", on_change=change_settings)
            st.text_area("Edit TAPGuard JSON", key="scenario_text", height=250, on_change=edited_model)
            st.file_uploader("Import a JSON workflow (max 1 MiB)", type=["json"], key="model_upload")
            st.button("Use imported model", on_click=use_upload, width="stretch",
                      disabled=st.session_state.get("model_upload") is None)
        st.caption("TAPGuard R7 · Local formal-model analysis. No LLM service is required.")


def hero() -> None:
    a, b = st.columns([5, 1.2])
    with a:
        st.markdown('<div class="tg-masthead"><div><div class="topline">TAPGUARD / RESEARCH WORKSPACE</div>'
                    '<h1>Workflow verification.</h1><p>Understand unsafe schedules, strategic control and checked ordering repairs.</p>'
                    '</div></div>', unsafe_allow_html=True)
    with b:
        st.button("Exit presentation view" if st.session_state["presentation_mode"] else "Focus mode",
                  on_click=toggle_presentation, width="stretch")


def welcome() -> None:
    heading("Get started", "Inspect a workflow, then check it.",
            "Dependencies constrain execution order. Independent actions may still interleave.")
    left, right = st.columns([3, 1.5], gap="large")
    with left:
        try:
            cfg, acts = parse_and_load(st.session_state["scenario_text"])
            preview_graph(cfg)
            st.caption(f"{len(acts)} actions · {len({a.actor for a in acts})} actors")
        except Exception as exc:
            st.error(f"This model cannot be displayed: {exc}")
    with right:
        st.markdown('<div class="tg-card"><div class="tg-feature-title">Three questions</div>'
                    '<div class="tg-feature-note">Can a violation occur?<br>Can a coalition force it?<br>'
                    'Can ordering repair it while preserving completion?</div></div>', unsafe_allow_html=True)
        mode = st.session_state["analysis_mode"]
        label = {"exhaustive": "Verify all interleavings", "bounded": "Check bounded interleavings",
                 "nominal": "Check listed order"}[mode]
        st.caption(MODE_LABELS[mode])
        st.button(label, type="primary", on_click=perform_verification, width="stretch", key="welcome_verify", disabled=studio_busy())
        st.info("Choose Guided Demo above for a step-by-step walkthrough using the live engine.")


def overview(run: dict) -> None:
    cfg, acts, result = run["cfg"], run["acts"], run["result"]
    heading("Model / Verification", "Verification result")
    scope_line(scope_text(run))
    st.markdown(verdict_html(result, full=run["bound"] == len(acts), nominal=run["nominal"]), unsafe_allow_html=True)
    left, right = st.columns([3, 1.6], gap="large")
    with left:
        preview_graph(cfg)
    with right:
        st.markdown('<div class="tg-mini-title">What does this mean?</div>', unsafe_allow_html=True)
        if result.violation:
            st.write(result.violation.message)
            st.button("Replay the unsafe execution", type="primary", on_click=go, args=("Witness",),
                      width="stretch", key="overview_trace")
            st.button("Compare with a scheduler", on_click=go, args=("Schedule lab",), width="stretch")
            if run["bound"] == len(acts) and not run["nominal"]:
                st.button("Explore ordering repairs", on_click=go, args=("Repair",), width="stretch")
        else:
            st.info("No counterexample was returned. Interpret this result using the displayed analysis scope.")
        st.caption("The interface analyses a formal workflow model, not a running agent framework.")
    with st.expander("Solver details and actions"):
        c1, c2, c3 = st.columns(3)
        c1.metric("Actions", len(acts)); c2.metric("Actors", len({a.actor for a in acts}))
        c3.metric("Explored states", result.explored_states)
        st.dataframe([{"Action": a.name, "Actor": a.actor, "Type": a.kind, "Duration": a.delay,
                       "Requires": ", ".join(a.requires) or "—"} for a in acts], hide_index=True, width="stretch")
        st.code(run["model_hash"], language="text")
    if st.session_state.get("source_label", "").startswith("Hermes"):
        with st.expander("Compare shared and isolated route models"):
            if st.button("Check both route models", key="compare_hermes", disabled=studio_busy()):
                submit_studio("compare_hermes", {})
            pair = st.session_state.get("hermes_comparison")
            if pair:
                for col, title, item in zip(st.columns(2), ("Shared route", "Isolated routes"), pair):
                    with col:
                        st.markdown(f"**{title}**")
                        st.markdown(verdict_html(item["result"], full=True, nominal=False), unsafe_allow_html=True)
                st.caption("Separate retrospective formal models; not a verification of the Hermes implementation.")


def attack_trace(run: dict) -> None:
    acts, ttl, result = run["acts"], run["ttl"], run["result"]
    heading("Counterexample", "Follow the unsafe execution", "Replay the witness returned by the model checker.")
    scope_line(scope_text(run))
    if not result.violation:
        st.info("This result has no counterexample to replay.")
        return
    trace = trace_steps(result, acts, ttl)
    if not trace:
        st.info("The violation occurs in the initial state; no action events are available.")
        return
    st.session_state.setdefault("replay_step", 0)
    st.session_state["replay_step"] = max(0, min(len(trace), st.session_state["replay_step"]))
    c1, c2, c3 = st.columns([1, 1, 2])
    c1.button("Previous event", on_click=step_change, args=(-1, len(trace)),
              disabled=st.session_state["replay_step"] == 0, width="stretch", key="trace_previous")
    c2.button("Next event", on_click=step_change, args=(1, len(trace)),
              disabled=st.session_state["replay_step"] == len(trace), width="stretch", key="trace_next")
    with c3:
        st.slider("Replay position", 0, len(trace), key="replay_step")
    pos = st.session_state["replay_step"]
    left, right = st.columns([2.2, 1.5], gap="large")
    with left:
        preview_graph(run["cfg"], trace=trace, focus=pos)
        if pos:
            row = trace[pos - 1]
            st.markdown(f'<div class="tg-callout"><b>Event {pos}/{len(trace)} · {e(row["action"])}</b><br>'
                        f'{e(row["agent"])} · Formal time {e(row["time"])}</div>', unsafe_allow_html=True)
        else:
            st.info("Initial state · no actions have executed.")
    with right:
        explanation = witness_explanation(acts, trace, pos, ttl)
        st.markdown(f'<div class="tg-mini-title">{e(explanation["title"])}</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="tg-explanation">{e(explanation["summary"])}</div>', unsafe_allow_html=True)
        if explanation["changes"]:
            st.table(explanation["changes"])
        if explanation.get("violation"):
            st.error(f"Policy violation: {explanation['violation']}")
        st.caption(explanation["scope"])
    with st.expander("Execution timeline"):
        st.dataframe(trace, hide_index=True, width="stretch")
        st.caption("Events with the same formal timestamp remain distinct ordered events.")
    with st.expander("Inspect full state"):
        state = replay_state(acts, trace, pos)
        st.json({"time": state.time, "executed_actions": list(state.executed),
                 "capabilities": [{"id": c.cap_id, "holder": c.holder, "expires_at": c.expires_at,
                                   "scope": sorted(c.scope)} for c in state.caps],
                 "data": [{"key": d.key, "value": d.value, "source": d.source,
                           "base_trusted": d.base_trusted, "created_step": d.created_step} for d in state.data],
                 "approvals": [{"actor": a.actor, "object": a.obj, "time": a.time} for a in state.approvals]})
    st.caption("A witness establishes reachability. Coalition forceability requires a separate game analysis.")
    st.button("Can a coalition force it?", on_click=go, args=("Adversaries",), key="trace_game")


def scheduler_lab(run: dict) -> None:
    acts, ttl = run["acts"], run["ttl"]
    heading("Schedule / Availability", "Explore scheduler behaviour")
    scope_line("E3 model execution · E2 exact probability under a uniformly enabled-action scheduler")
    st.caption("The E3 view is a model simulation, not a live LangGraph execution. E2 calculates monitor refusal, not deployment failure frequency.")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("Simulate super-step schedule", type="primary", key="run_bsp", disabled=studio_busy()):
            submit_studio("schedule", {"run": run})
    with c2:
        if st.button("Calculate refusal probability", key="run_monitor", disabled=studio_busy() or len(acts) > 14):
            submit_studio("monitor", {"run": run})
    if len(acts) > 14:
        st.info("Interactive monitor calculation is limited to 14 actions.")
    sch = st.session_state.get("scheduler_result")
    if sch is not None:
        c1, c2, c3 = st.columns(3)
        c1.metric("Executed actions", f"{sch['executed']} / {len(acts)}")
        c2.metric("Super-steps", len(sch["groups"]))
        c3.metric("E3 violation", sch["violation"] or "None in this schedule")
        st.dataframe(table_for_bsp(sch), hide_index=True, width="stretch")
    mon = st.session_state.get("monitor_result")
    if mon is not None:
        heading("Monitor", "Exact refusal probability")
        c1, c2, c3 = st.columns(3)
        c1.metric("Refusal probability", f"{100 * mon['abort_probability']:.1f}%")
        c2.metric("Refusal after a prior effect", f"{100 * mon['partial_after_effect_probability']:.1f}%")
        c3.metric("Mean completed-action share at refusal", f"{100 * mon['share_complete_when_refused']:.1f}%")
        st.caption("A pre-effect monitor refuses the first violating effect. These values describe the selected finite scheduler model.")
    if sch is None and mon is None:
        st.info("Choose an analysis above. Results are retained while you inspect this model.")


def coalitions(run: dict) -> None:
    acts, ttl = run["acts"], run["ttl"]
    heading("Strategic analysis", "Can a coalition force a violation?",
            "Test adversarial control against legal orchestrator choices under explicit game rules.")
    actors = sorted({a.actor for a in acts})
    if "coalition" in st.session_state:
        st.session_state["coalition"] = [a for a in st.session_state["coalition"] if a in actors]
    st.multiselect("Controlled actors", actors, key="coalition",
                   on_change=change_coalition)
    st.selectbox("Orchestrator idle rule", ["halt", "resume"], key="idle", on_change=change_game_semantics,
                 format_func=lambda x: "Irreversible halt (paper semantics)" if x == "halt" else "Resume (robustness variant)")
    idle = st.session_state.get("idle", "halt")
    scope_line(f"Finite reachability game · Progress required · Idle rule: {idle}")
    left, right = st.columns(2, gap="large")
    with left:
        if st.button("Analyse selected coalition", type="primary", disabled=studio_busy() or len(acts) > 14, key="analyse_coalition"):
            submit_studio("game", {"run": run, "coalition": st.session_state.get("coalition", []), "idle": idle})
        gr = st.session_state.get("game_result")
        if gr is not None:
            if gr["forceable"]:
                st.error("Coalition CAN force a violation under the selected game semantics.")
            else:
                st.success("Coalition CANNOT force a violation under the selected game semantics.")
            st.caption(gr["semantics"])
            with st.expander("Game details and representative play"):
                st.metric("Game nodes", gr["game_nodes"])
                st.code(" → ".join(gr["representative_play"]) or "No winning play", language="text")
                st.caption(gr["note"])
    with right:
        limited = len(acts) > 12 or len(actors) > 7
        if st.button("Find minimal winning coalitions", disabled=studio_busy() or limited, key="find_minimal"):
            submit_studio("minimal_coalitions", {"run": run, "idle": idle})
        mr = st.session_state.get("minimal_result")
        if mr is not None:
            st.markdown(f"**Minimal winning coalitions · idle: {e(mr['idle'])}**")
            for coalition in mr["minimal_winning_coalitions"]:
                st.write("{ " + ", ".join(coalition) + " }")
            if not mr["minimal_winning_coalitions"]:
                st.info("No winning coalition under the displayed semantics.")
            st.caption(f"Inclusion-minimal sets · {mr['number_of_game_queries']} game queries")
        if limited:
            st.caption("Enumeration is limited to 12 actions and 7 actors.")
    if len(acts) > 14:
        st.info("Interactive coalition analysis is limited to 14 actions.")
    st.button("Explore ordering repairs", on_click=go, args=("Repair",), key="game_repair")


def matching_after(run: dict, method: str, edges: list[tuple[str, str]]) -> dict | None:
    after = st.session_state.get("after_result")
    if (after and after.get("base_model_hash") == run["model_hash"]
            and after.get("method") == method
            and [tuple(x) for x in after.get("edges", [])] == [tuple(x) for x in edges]):
        return after
    return None


def render_comparison(run: dict, after: dict) -> None:
    heading("Before / After", "What the repair changes")
    scope_line("Full finite-model safety check · Every maximal repaired run completes all actions")
    cost = after["relative_cost"]
    rows = [
        {"Property": "Reachable violation", "Original model": run["result"].violation.kind if run["result"].violation else "None in checked scope",
         "Repaired model": "None after full check"},
        {"Property": "All-action completion", "Original model": "Not checked", "Repaired model": "Verified: every maximal run"},
        {"Property": "Added prerequisites", "Original model": "—", "Repaired model": str(len(after["edges"]))},
        {"Property": "Critical-path duration", "Original model": str(after["critical_path_before"]), "Repaired model": str(after["critical_path_after"])},
        {"Property": "Critical-path change", "Original model": "—", "Repaired model": f"{100 * cost:+.1f}%" if after["critical_path_before"] else "No change (zero-duration model)"},
    ]
    comp = st.session_state.get("comparison_result")
    if comp and comp.get("base_model_hash") == run["model_hash"] and comp.get("model_hash") == after["model_hash"]:
        if comp.get("monitor"):
            rows.append({"Property": "Monitor refusal probability", "Original model": f"{100 * comp['monitor']['before']['abort_probability']:.1f}%",
                         "Repaired model": f"{100 * comp['monitor']['after']['abort_probability']:.1f}%"})
        if comp.get("scheduler"):
            rows.append({"Property": "E3 schedule violation", "Original model": comp['scheduler']['before']['violation'] or "None in this schedule",
                         "Repaired model": comp['scheduler']['after']['violation'] or "None in this schedule"})
    else:
        rows.append({"Property": "Monitor / scheduler comparison", "Original model": "Not calculated", "Repaired model": "Not calculated"})
    st.table(rows)
    st.caption("Durations are model time units. Monitor values use the uniform enabled-action scheduler; E3 is one model schedule.")
    if st.button("Calculate monitor and schedule comparison", key="calculate_comparison", disabled=studio_busy()):
        submit_studio("comparison", {"run": run, "after": after, "include_monitor": len(run["acts"]) <= 14, "include_schedule": True})
    with st.expander("Solver details"):
        st.write({"original_explored_states": run["result"].explored_states,
                  "repaired_explored_states": after["result"].explored_states,
                  "original_model_hash": run["model_hash"], "repaired_model_hash": after["model_hash"]})
    c1, c2 = st.columns(2)
    with c1:
        st.download_button("Download repaired JSON", json.dumps(after["cfg"], indent=2) + "\n",
                           file_name="tapguard_repaired.json", mime="application/json", key="download_repaired")
    with c2:
        st.button("Open repaired model in Studio", on_click=open_patched_scenario, key="open_repaired")
    st.caption("A prerequisite-only change to the formal model. Guided repairs do not establish minimum edge count or optimal execution time.")


def guided_repair_view(run: dict) -> None:
    acts, ttl = run["acts"], run["ttl"]
    scope_line("E7b heuristic · Candidate safety and completion checked · Minimality not guaranteed")
    if len(acts) > 16:
        st.info("Interactive guided repair is limited to 16 actions.")
        return
    if st.button("Find guided ordering repair", type="primary", key="guided_run", disabled=studio_busy()):
        submit_studio("guided_repair", {"run": run, "max_edges": 12})
    out = st.session_state.get("guided_result")
    if out is None:
        st.info("Run the search to obtain an engine-checked candidate. The nine-action E7b example illustrates several added constraints.")
        return
    if not out.get("found"):
        st.warning(out.get("reason", "No candidate was returned within the search limits."))
        return
    if not out.get("verified_safe_and_goal_preserving"):
        st.error("No accepted repair: candidate checking did not establish both safety and full completion.")
        return
    edges = [tuple(x) for x in out["edges"]]
    st.success(f"Checked candidate: {len(edges)} additional prerequisite(s).")
    preview_graph(run["cfg"], extra_edges=edges)
    st.code("\n".join(f"{a} → {b}" for a, b in edges) or "No additional prerequisite", language="text")
    with st.expander("Why these orderings?"):
        st.caption("Each row records the unsafe prefix blocked during search. Redundant edges may be removed from the final set.")
        st.dataframe([{"Round": i + 1, "Blocked witness": " → ".join(item["bad_prefix"]),
                       "Added ordering": " → ".join(item["edge"])} for i, item in enumerate(out["search_rounds"])],
                     hide_index=True, width="stretch")
    if st.button("Apply prerequisites and recheck", type="primary", key="recheck_guided", disabled=studio_busy()):
        submit_studio("recheck", {"run": run, "edges": edges, "method": "guided"})
    after = matching_after(run, "guided", edges)
    if after:
        render_comparison(run, after)


def repair_studio(run: dict) -> None:
    heading("Checked repair", "Repair the ordering, then recheck")
    if run["result"].violation is None or run["bound"] != len(run["acts"]) or run["nominal"]:
        st.info("Repair search requires a violation found by exhaustive exploration at the full action bound.")
        return
    st.radio("Repair method", ["single-edge", "guided"], key="repair_mode", horizontal=True,
             format_func=lambda x: "One ordering constraint" if x == "single-edge" else "Multiple constraints (guided)",
             on_change=change_repair_selection)
    if st.session_state["repair_mode"] == "guided":
        guided_repair_view(run)
        return
    scope_line("Exhaustive one-edge search · Original all-actions completion goal retained")
    if st.button("Find verified one-edge repairs", type="primary", disabled=studio_busy() or len(run["acts"]) > 10, key="find_one_edge"):
        submit_studio("one_edge_repairs", {"run": run})
    if len(run["acts"]) > 10:
        st.info("One-edge search is limited to 10 actions. Use guided repair for supported larger examples.")
    repairs = st.session_state.get("repairs")
    if repairs is None:
        return
    if not repairs:
        st.warning("No safe, goal-preserving one-edge repair was found.")
        return
    st.success(f"{len(repairs)} checked candidate(s) returned.")
    chosen = st.selectbox("Additional prerequisite", list(repairs), key="repair_choice",
                          format_func=lambda edge: f"Run {edge[0]} BEFORE {edge[1]}", on_change=change_repair_selection)
    preview_graph(run["cfg"], extra_edge=chosen)
    with st.expander("Why this ordering?"):
        trace = trace_steps(run["result"], run["acts"], run["ttl"])
        names = [row["action"] for row in trace]
        before, after_name = chosen
        st.write(f"Make {before} a prerequisite of {after_name}.")
        if after_name in names and (before not in names or names.index(before) > names.index(after_name)):
            st.write(f"The original witness executes {after_name} before {before} has executed. This ordering excludes that witness.")
        st.caption("Candidate acceptance also checks other permitted schedules and the all-actions completion goal.")
    if st.button("Apply prerequisite and recheck", type="primary", key="recheck_single", disabled=studio_busy()):
        submit_studio("recheck", {"run": run, "edges": [chosen], "method": "single-edge"})
    after = matching_after(run, "single-edge", [chosen])
    if after:
        render_comparison(run, after)


def report_page(run: dict) -> None:
    heading("Reproducibility", "Export the evidence", "Keep the checked models, results and assumptions together.")
    scope_line(scope_text(run))
    try:
        report = build_evidence(run, after=st.session_state.get("after_result"),
            game=st.session_state.get("game_result"), minimal=st.session_state.get("minimal_result"),
            scheduler=st.session_state.get("scheduler_result"), monitor=st.session_state.get("monitor_result"),
            guided=st.session_state.get("guided_result"), comparison=st.session_state.get("comparison_result"))
    except Exception as exc:
        st.error(f"Evidence is not ready: {exc}")
        return
    st.success("Evidence ready for download.")
    c1, c2, c3 = st.columns(3)
    with c1:
        st.download_button("Download evidence bundle", evidence_zip(report), file_name="tapguard_evidence.zip",
                           mime="application/zip", type="primary", key="download_bundle")
    with c2:
        st.download_button("Download report JSON", json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                           file_name="tapguard_report.json", mime="application/json", key="download_report")
    with c3:
        st.download_button("Download original model", json.dumps(run["cfg"], indent=2) + "\n",
                           file_name="tapguard_original.json", mime="application/json", key="download_original")
    with st.expander("Inspect the readable summary"):
        st.text(run_summary(report))
    with st.expander("Inspect the complete report"):
        st.json(report)
    with st.expander("Reproduce this evidence"):
        st.write("Save the evidence ZIP, then open Evidence checker to upload it and reproduce its analyses in the application.")
        st.button("Open evidence checker", key="open_evidence_checker", on_click=open_evidence_checker)
        st.caption("The checker uses a separate workspace and preserves your Studio model and results.")
        st.write("You can also run the reproduction command from the release directory:")
        st.code("TAPGuard_Demo/.venv-ui/bin/python TAPGuard_Demo/reproduce_evidence.py tapguard_evidence.zip --output reproduction.json --timeout 30", language="bash")
        st.caption("The command checks the models, reruns the recorded analyses and reports semantic and environment differences.")
    with st.expander("Assumptions and limits"):
        st.markdown("""
- **Model:** atomic, one-shot actions, prerequisites, explicit capabilities, approvals and provenance.
- **Verification:** full action-bound exploration supports the finite-model claim; nominal and shorter checks have restricted scope.
- **Game:** forceability depends on the displayed progress and idle rules. A representative play alone is not a winning-strategy certificate.
- **Repair:** accepted repairs preserve safety and all-actions completion. E7b is a heuristic, not a proof of minimum edge count or optimal duration.
- **Scheduler / monitor:** E3 is one deterministic model schedule; E2 is a probability calculation under uniform enabled-action choices.
- **Hermes:** the examples are retrospective formal abstractions, not verification or patches of upstream source code.
- **Interactive limits:** JSON 1 MiB / 60 actions; coalition game 14 actions; minimal coalitions 12 actions / 7 actors; one-edge repair 10 actions; guided repair 16 actions; monitor 14 actions.
""")


def initialise_studio() -> None:
    first = next(iter(PRESETS))
    st.session_state.setdefault("scenario_text", read_preset(first))
    for key, value in {"example_choice": first, "source_label": first, "origin_preset": first,
                       "analysis_mode": "exhaustive", "presentation_mode": False,
                       "page": "Workbench", "idle": "halt", "repair_mode": "single-edge"}.items():
        st.session_state.setdefault(key, value)


def main() -> None:
    # Streamlit removes widget values when a view stops rendering the widget.
    # Retain these controls as Studio session preferences across section changes,
    # otherwise a saved result could be shown next to a newly reset idle rule.
    for key in ("page", "idle", "coalition", "repair_mode", "repair_choice", "replay_step", "bound"):
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]
    initialise_studio()
    collect_studio_job()
    st.session_state.setdefault("workspace_mode", "Studio")
    st.session_state.setdefault("previous_workspace_mode", "Studio")
    st.session_state.setdefault("analysis_timeout_s", 30)
    workspace_control, time_control, presentation_control = st.columns([3, 1, 1.25], vertical_alignment="center")
    with workspace_control:
        st.radio("Workspace mode", ["Studio", "Guided Demo", "Evidence checker"], horizontal=True, key="workspace_mode",
                 on_change=switch_workspace)
    with time_control:
        st.number_input("Time limit (s)", min_value=1, max_value=300, step=1, key="analysis_timeout_s",
                        help="Wall-clock limit for each new analysis, including worker startup. Changing it applies to the next analysis.")
    if st.session_state["workspace_mode"] == "Guided Demo":
        with presentation_control:
            st.toggle("Presentation view", key="gd_presentation_mode")
        if st.session_state["gd_presentation_mode"]:
            st.markdown(PRESENTATION_CSS, unsafe_allow_html=True)
        from guided_demo import render_guided_demo
        render_guided_demo(on_exit=exit_guided, on_open_model=open_model_in_studio,
                           on_check_evidence=open_evidence_checker)
        return
    if st.session_state["workspace_mode"] == "Evidence checker":
        from evidence_checker import render_evidence_checker
        render_evidence_checker()
        return
    sidebar_setup()
    if st.session_state["presentation_mode"]:
        st.markdown(PRESENTATION_CSS, unsafe_allow_html=True)
    hero()
    if studio_busy():
        render_job(st.session_state["studio_job"], finish_studio_job)
    if st.session_state.get("error"):
        st.error(st.session_state["error"])
    if st.session_state.get("analysis_notice"):
        st.warning(st.session_state["analysis_notice"])
    run = st.session_state.get("run")
    if run is None:
        welcome()
        return
    st.radio("Analysis sections", PAGES, key="page", horizontal=True, format_func=PAGE_LABELS.get)
    views = {"Workbench": overview, "Schedule lab": scheduler_lab, "Witness": attack_trace,
             "Adversaries": coalitions, "Repair": repair_studio, "Evidence": report_page}
    views[st.session_state["page"]](run)


if __name__ == "__main__":
    main()
