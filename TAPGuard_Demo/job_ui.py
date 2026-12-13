"""Small Streamlit fragment for the independent analysis job runner."""
from __future__ import annotations

from typing import Callable

import streamlit as st

from jobs import Job, cancel_job, poll_job


@st.fragment(run_every=0.25)
def _job_fragment(job: Job, on_terminal: Callable[[dict], None]) -> dict:
    snapshot = poll_job(job)
    if snapshot["state"] == "running":
        st.info(f"Analysis running · {snapshot['elapsed_s']:.1f} s elapsed · {job.timeout_s:g} s time budget")
        st.caption("The analysis runs in a separate process. Cancelling stops the computation.")
        if st.button("Cancel analysis", key=f"job_cancel_{job.job_id}", width="stretch"):
            snapshot = cancel_job(job)
    if snapshot["state"] != "running":
        # The acknowledgement lives with this handle, so completed jobs do
        # not leave an ever-growing collection of Streamlit session keys.
        with job._lock:
            deliver = not job._cache.get("ui_terminal_delivered", False)
            if deliver:
                job._cache["ui_terminal_delivered"] = True
        if deliver:
            on_terminal(snapshot)
            st.rerun(scope="app")
    return snapshot


def render_job(job: Job, on_terminal: Callable[[dict], None]) -> dict:
    """Poll in a 250 ms fragment, deliver the terminal snapshot once, rerun app.

    The caller checks its session generation/model before adopting a completed
    result, clears its job reference and calls dispose_job after delivery.
    """
    return _job_fragment(job, on_terminal)


render_job_ui = render_job
