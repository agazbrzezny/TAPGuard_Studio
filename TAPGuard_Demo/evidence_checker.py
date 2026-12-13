"""Independent upload-and-reproduce workspace for TAPGuard evidence.

Only ec_* session keys are owned here. Parsing uses the shared safe reader;
reproduction uses the existing supervised worker. Uploaded models are never
imported into, or substituted for, the Studio or Guided Demo workspace.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

import streamlit as st

from job_ui import render_job
from jobs import cancel_job, dispose_job, poll_job, start_job
from reproduction import MAX_INPUT_BYTES, load_evidence


def _init_state() -> None:
    defaults = {"ec_generation": 0, "ec_uploader_epoch": 0, "ec_report": None,
                "ec_digest": None, "ec_name": None, "ec_error": None,
                "ec_result": None, "ec_download": None}
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def _safe_name(name: str | None) -> str:
    name = str(name or "evidence.json").replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(char for char in name if ord(char) >= 32)[:180] or "evidence.json"


def _store_result(result: dict, *, snapshot: dict, digest: str, name: str) -> None:
    output = copy.deepcopy(result)
    output["checker_input"] = {"sha256": digest, "filename": name}
    output["checker_job"] = {key: snapshot[key] for key in ("job_id", "operation", "state", "elapsed_s")
                             if key in snapshot}
    # ASCII encoding also handles any escaped Unicode in an uploaded report.
    encoded = (json.dumps(output, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
    st.session_state["ec_result"] = output
    st.session_state["ec_download"] = encoded


def _incomplete_result(state: str, message: str) -> dict:
    return {"status": state, "semantic_match": None, "checks": [],
            "environment_checks": [], "error": message,
            "scope": "No completed reproduction verdict is available for this attempt."}


def cancel_evidence_job(reason: str | None = None) -> dict | None:
    """Stop the active checker job, retaining the loaded evidence.

    With no active job this is a no-op, so completed results survive workspace
    navigation. A cancelled attempt can be downloaded as an incomplete report.
    """
    _init_state()
    record = st.session_state.pop("ec_job", None)
    if record is None:
        return None
    st.session_state["ec_generation"] += 1
    try:
        snapshot = cancel_job(record["job"])
        # A finished but not yet adopted response is also discarded when its
        # owner leaves/replaces the recipient. It is not shown as a new result.
        snapshot = {**snapshot, "state": "cancelled"}
        snapshot.pop("result", None)
        message = reason or "Reproduction cancelled. No completed result was accepted."
        if record["digest"] == st.session_state.get("ec_digest"):
            _store_result(_incomplete_result("cancelled", message), snapshot=snapshot,
                          digest=record["digest"], name=record["name"])
        return snapshot
    finally:
        dispose_job(record["job"])


def set_evidence_input(data: bytes | bytearray | None, filename: str = "evidence.json") -> bool:
    """Validate new upload bytes, or explicitly remove the current input.

    This also serves the uploader callback and AppTest fixtures. A missing
    uploader widget on a workspace return does NOT call this function.
    """
    _init_state()
    cancel_evidence_job("The evidence input changed; the previous reproduction was discarded.")
    st.session_state["ec_generation"] += 1
    for key in ("ec_report", "ec_digest", "ec_name", "ec_error", "ec_result", "ec_download"):
        st.session_state[key] = None
    if data is None:
        return False
    st.session_state["ec_name"] = _safe_name(filename)
    try:
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("Upload a ZIP or JSON evidence file.")
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError("Evidence input exceeds the 25 MiB limit.")
        raw = bytes(data)
        st.session_state["ec_digest"] = hashlib.sha256(raw).hexdigest()
        st.session_state["ec_report"] = load_evidence(raw)
    except Exception as exc:
        st.session_state["ec_error"] = f"{type(exc).__name__}: {exc}"[:2400]
        return False
    return True


def _upload_changed(widget_key: str) -> None:
    uploaded = st.session_state.get(widget_key)
    if uploaded is None:
        set_evidence_input(None)
    else:
        set_evidence_input(uploaded.getvalue(), uploaded.name)


def _clear_input() -> None:
    set_evidence_input(None)
    # A new widget identity clears the visible uploader before its next render.
    st.session_state["ec_uploader_epoch"] += 1


def start_evidence_reproduction() -> bool:
    """Start one real reproduction using the global budget for this attempt."""
    _init_state()
    if st.session_state.get("ec_job") is not None:
        return False
    report, digest = st.session_state.get("ec_report"), st.session_state.get("ec_digest")
    if report is None or not digest:
        st.session_state["ec_error"] = "Upload a valid evidence ZIP or JSON report before reproducing its analyses."
        return False
    st.session_state["ec_generation"] += 1
    st.session_state["ec_error"] = None
    st.session_state["ec_result"] = None
    st.session_state["ec_download"] = None
    try:
        job = start_job("reproduce_evidence", {"report": copy.deepcopy(report)},
                        timeout_s=float(st.session_state.get("analysis_timeout_s", 30)))
    except Exception as exc:
        st.session_state["ec_error"] = f"Unable to start reproduction: {type(exc).__name__}: {exc}"[:2400]
        return False
    st.session_state["ec_job"] = {"job": job, "job_id": job.job_id, "digest": digest,
                                   "generation": st.session_state["ec_generation"],
                                   "name": st.session_state["ec_name"]}
    return True


def _finish_evidence_job(snapshot: dict) -> None:
    record = st.session_state.get("ec_job")
    if record is None or snapshot.get("job_id") != record["job_id"]:
        return  # A callback belonging to a discarded or different job.
    if snapshot.get("state") == "running":
        return
    st.session_state.pop("ec_job", None)
    try:
        if (record["generation"] != st.session_state.get("ec_generation")
                or record["digest"] != st.session_state.get("ec_digest")
                or st.session_state.get("ec_report") is None):
            return
        if snapshot.get("state") == "completed":
            result = snapshot.get("result")
            if not isinstance(result, dict):
                result = _incomplete_result("error", "The reproduction worker returned an invalid response.")
        else:
            state = snapshot.get("state")
            status = state if state in {"cancelled", "timed_out"} else "error"
            result = _incomplete_result(status, snapshot.get("error") or "Reproduction did not complete.")
        _store_result(result, snapshot=snapshot, digest=record["digest"], name=record["name"])
    finally:
        dispose_job(record["job"])


def collect_evidence_job() -> dict | None:
    """Poll once and adopt a current terminal result; convenient for AppTest."""
    record = st.session_state.get("ec_job")
    if record is None:
        return None
    snapshot = poll_job(record["job"])
    if snapshot["state"] != "running":
        _finish_evidence_job(snapshot)
    return snapshot


def evidence_preview(report: dict) -> dict:
    """Concise preview of already validated claims, without running analyses."""
    experiment = report.get("artifact_kind", "analysis") == "experiment"
    labels = [("original", "Experimental variant" if experiment else "Original model"),
              ("repaired", "Accepted repaired model")]
    models = []
    verdicts = {"violation_found": "Violation recorded",
                "no_reachable_violation": "No reachable violation recorded",
                "no_violation_in_limited_check": "No violation recorded in limited check"}
    for key, label in labels:
        record = report.get(key)
        if record is None:
            continue
        analysis = record["analysis"]
        mode = analysis["mode"]
        scope = ("Full finite-model check" if analysis["full_finite_model_check"] else
                 "Listed order only" if mode == "nominal" else "Bounded interleaving check")
        models.append({"Model": label, "Actions": analysis["action_count"],
                       "Recorded scope": f"{scope}; {analysis['bound']}/{analysis['action_count']} actions",
                       "Recorded result": verdicts.get(analysis["verdict"], "See recorded analysis"),
                       "Model SHA-256": record["model_hash"]})
    return {"schema": str(report["schema_version"]), "studio": str(report.get("studio_version", "Not recorded")),
            "artifact": "Experimental variant" if experiment else "Analysis evidence",
            "experimental": experiment, "models": models}


def comparison_status(result: dict) -> dict:
    """Keep semantic agreement and environment agreement as separate axes."""
    checks = result.get("checks") or []
    env = result.get("environment_checks") or []
    if result.get("semantic_match") is False or any(row.get("status") == "mismatch" for row in checks):
        formal = "mismatch"
    elif checks and all(row.get("status") == "match" for row in checks) and result.get("semantic_match") is True:
        formal = "match"
    elif checks:
        formal = "inconclusive"
    else:
        formal = "not_checked"
    states = {row.get("status") for row in env}
    if not env:
        environment = "not_checked"
    elif "unavailable" in states:
        environment = "unavailable"
    elif "different" in states:
        environment = "different"
    elif states == {"match"}:
        environment = "match"
    else:
        environment = "inconclusive"
    return {"formal": formal, "environment": environment,
            "complete_match": result.get("status") == "match" and formal == "match" and environment == "match"}


def _render_preview(report: dict) -> None:
    preview = evidence_preview(report)
    st.subheader("Validated input")
    st.text(f"Loaded evidence: {st.session_state['ec_name']}")
    columns = st.columns(3)
    columns[0].metric("Evidence schema", preview["schema"])
    columns[1].metric("Recorded Studio", preview["studio"])
    columns[2].metric("Artifact", preview["artifact"])
    st.dataframe([{**row, "Model SHA-256": row["Model SHA-256"][:16] + "…"} for row in preview["models"]],
                 hide_index=True, width="stretch")
    st.caption("The file structure and model hashes have been validated. These are uploaded claims; use Reproduce analyses to check them with the local engine.")
    if preview["experimental"]:
        st.info("Experimental variant · Safety replay only. Completion was not checked for this variant; parent completion is not rechecked.")
        context = report["experiment"]
        st.markdown("**Recorded change: removed prerequisite**")
        st.code(" → ".join(context["removed_edge"]), language="text")
        with st.expander("Experiment parents and scope"):
            st.dataframe([
                {"Context model": "Parent original model", "Model SHA-256": context["base_model_hash"]},
                {"Context model": "Parent accepted repair", "Model SHA-256": context["accepted_model_hash"]},
                {"Context model": "Experimental variant being reproduced", "Model SHA-256": context["variant_model_hash"]},
            ], hide_index=True, width="stretch")
            st.caption("Parent models establish the recorded change. Their results and completion checks are not rerun by this experimental evidence replay.")
    with st.expander("Input identities and recorded scope"):
        st.text(f"Uploaded file SHA-256: {st.session_state['ec_digest']}")
        for row in preview["models"]:
            st.text(f"{row['Model']}: {row['Model SHA-256']}")
        st.text(str(report.get("scope", "Finite-model analyses under their recorded settings.")))


def _render_result(result: dict) -> None:
    st.subheader("Reproduction result")
    status, axes = result.get("status", "error"), comparison_status(result)
    if axes["complete_match"]:
        st.success("Recorded formal results reproduced in a matching environment.")
    elif status == "environment_diff":
        st.warning("Formal results match, but the recorded and current environments differ.")
    elif status == "mismatch":
        st.error("At least one recorded formal result did not reproduce.")
    elif status == "inconclusive":
        st.warning("Reproduction is inconclusive. Inspect the available formal checks and environment history separately.")
    elif status == "timed_out":
        st.warning("Time limit reached. No completed reproduction verdict is available.")
    elif status == "cancelled":
        st.info("Reproduction cancelled. No completed reproduction verdict was accepted.")
    else:
        st.error("Reproduction could not establish a complete result.")
    labels = {"match": "Match", "mismatch": "Mismatch", "different": "Different",
              "unavailable": "History unavailable", "not_checked": "Not compared", "inconclusive": "Inconclusive"}
    left, right = st.columns(2)
    left.metric("Formal-result agreement", labels[axes["formal"]])
    right.metric("Environment agreement", labels[axes["environment"]])
    st.caption("Agreement reproduces the recorded model claims. An unsafe result can reproduce correctly; agreement is not a new claim that the model is safe.")
    if result.get("error"):
        st.text(str(result["error"])[:2400])
    checks = result.get("checks") or []
    if checks:
        st.markdown("**Per-operation checks**")
        st.dataframe([{"Operation": row.get("operation", "Unknown"), "Agreement": row.get("status", "Unknown"),
                       "Detail": row.get("reason", "")} for row in checks], hide_index=True, width="stretch")
        for row in checks:
            with st.expander(f"{row.get('operation', 'Operation')} · {row.get('status', 'unknown')}"):
                if row.get("reason"):
                    st.text(str(row["reason"]))
                if "expected" in row or "actual" in row:
                    st.json({"recorded": row.get("expected"), "reproduced": row.get("actual")})
    environments = result.get("environment_checks") or []
    if environments:
        with st.expander("Environment comparisons"):
            st.dataframe([{"Operation": row.get("operation", "Unknown"), "Agreement": row.get("status", "Unknown"),
                           "Changed fields": ", ".join(str(item.get("field", "")) for item in row.get("differences", []))}
                          for row in environments], hide_index=True, width="stretch")
            for row in environments:
                if row.get("differences"):
                    st.markdown(f"**{row.get('operation', 'Operation')}**")
                    st.json(row["differences"])
                elif row.get("message"):
                    st.text(str(row["message"]))
    for note in result.get("notes") or []:
        st.text(str(note))
    if st.session_state.get("ec_download") is not None:
        st.download_button("Download reproduction report", data=st.session_state["ec_download"],
                           file_name="tapguard_reproduction_report.json", mime="application/json",
                           key="ec_download_report", on_click="ignore", width="stretch")


def render_evidence_checker() -> None:
    """Render the standalone workspace without importing models into Studio."""
    _init_state()
    collect_evidence_job()
    st.subheader("Check an evidence bundle")
    st.write("Upload TAPGuard evidence and rerun its recorded analyses with the local verifier. Your Studio and Guided Demo inputs remain separate.")
    key = f"ec_file_{st.session_state['ec_uploader_epoch']}"
    st.file_uploader("Upload evidence bundle ZIP/JSON", type=["zip", "json"], key=key,
                     max_upload_size=MAX_INPUT_BYTES // (1024 * 1024),
                     help="Evidence ZIP or report.json, up to 25 MiB. Files are parsed as data; archive contents are not extracted or executed.",
                     on_change=_upload_changed, args=(key,))
    # Do not equate a missing/recreated uploader widget with explicit removal.
    # Loaded report/name/results persist when switching workspaces.
    if st.session_state.get("ec_error"):
        st.error("Unable to use this evidence input or start reproduction.")
        st.text(st.session_state["ec_error"])
    report = st.session_state.get("ec_report")
    if report is not None:
        _render_preview(report)
    else:
        st.info("Load an evidence ZIP or report JSON to preview the model and its recorded analysis scope.")
    controls = st.columns([2, 1])
    controls[0].button("Reproduce analyses", key="ec_reproduce", type="primary", width="stretch",
                       on_click=start_evidence_reproduction,
                       disabled=report is None or st.session_state.get("ec_job") is not None)
    controls[1].button("Clear loaded evidence", key="ec_clear", on_click=_clear_input,
                       disabled=st.session_state.get("ec_name") is None, width="stretch")
    st.caption(f"The next reproduction uses a {st.session_state.get('analysis_timeout_s', 30):g}-second wall-time budget for the whole job. Loaded evidence is retained when you switch workspaces.")
    record = st.session_state.get("ec_job")
    if record is not None:
        render_job(record["job"], _finish_evidence_job)
    result = st.session_state.get("ec_result")
    if result is not None:
        _render_result(result)
