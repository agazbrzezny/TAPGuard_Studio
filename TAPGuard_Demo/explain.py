"""Explanations derived from canonical TAPGuard witness states.

This module presents state differences; it does not decide safety, infer a
minimal cause, or turn a witness into a coalition strategy certificate.
"""
from __future__ import annotations

from typing import Any

from adapter import replay_state
from tapguard.model import State
from tapguard.properties import check_state


SCOPE = (
    "Formal witness replay. The explanation describes this execution; "
    "it is not a minimal-cause proof or a coalition forceability result."
)
ABSENT = "Not present"


def _latest_data(state: State) -> dict:
    """Use action steps, not timestamps: several observations can have t=0."""
    return {
        key: state.latest_datum_before(key, state.step + 1)
        for key in sorted({datum.key for datum in state.data})
    }


def _label(datum, step: int) -> str:
    return ABSENT if datum is None else datum.label_at(step).value.title()


def _cap_text(cap) -> str:
    if cap is None:
        return ABSENT
    return (
        f"Holder: {cap.holder}; tool: {cap.tool}; "
        f"scope: {{{', '.join(sorted(cap.scope))}}}; "
        f"valid time: [{cap.issued_at}, {cap.expires_at}]; "
        f"remaining depth: {cap.depth_left}"
    )


def _change(rows: list, field: str, before: Any, after: Any) -> None:
    if before != after:
        rows.append({"Field": field, "Before": str(before), "After": str(after)})


def _state_changes(before: State, after: State) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    old_data, new_data = _latest_data(before), _latest_data(after)
    for key in sorted(old_data.keys() | new_data.keys()):
        old, new = old_data.get(key), new_data.get(key)
        _change(rows, f"Data: {key}", ABSENT if old is None else old.value,
                ABSENT if new is None else new.value)
        _change(rows, f"Provenance: {key}", _label(old, before.step), _label(new, after.step))
        _change(rows, f"Source: {key}", ABSENT if old is None else old.source,
                ABSENT if new is None else new.source)
        old_ver = None if old is None else old.latest_verification_at(before.step)
        new_ver = None if new is None else new.latest_verification_at(after.step)
        if old_ver != new_ver:
            def verification_text(record):
                if record is None:
                    return "No verification record"
                authority = "authorised" if record.authorized else "unauthorised"
                return f"{record.actor} at step {record.step} ({authority})"
            _change(rows, f"Verification: {key}", verification_text(old_ver), verification_text(new_ver))

    old_caps = {cap.cap_id: cap for cap in before.caps}
    new_caps = {cap.cap_id: cap for cap in after.caps}
    for cap_id in sorted(old_caps.keys() | new_caps.keys()):
        old, new = old_caps.get(cap_id), new_caps.get(cap_id)
        _change(rows, f"Capability: {cap_id}", _cap_text(old), _cap_text(new))
        if old is not None and new is not None:
            _change(rows, f"Capability valid at model time: {cap_id}",
                    "Yes" if old.valid_at(before.time) else "No",
                    "Yes" if new.valid_at(after.time) else "No")

    for request in after.requests[len(before.requests):]:
        _change(rows, f"Request: {request.obj}", ABSENT,
                f"{request.actor} at t={request.time}, step {request.step}")
    for approval in after.approvals[len(before.approvals):]:
        previous = before.latest_approval_before(approval.obj, before.step + 1)
        old_text = ABSENT if previous is None else f"{previous.actor} at t={previous.time}, step {previous.step}"
        _change(rows, f"Approval: {approval.obj}", old_text,
                f"{approval.actor} at t={approval.time}, step {approval.step}")
    for effect in after.commits[len(before.commits):] + after.tool_calls[len(before.tool_calls):]:
        operation = effect.obj if effect.kind == "commit" else f"{effect.tool}.{effect.operation}"
        _change(rows, f"Recorded effect: {effect.action_name}", "Not executed",
                f"{effect.actor}: {operation} at t={effect.time}")
    _change(rows, "Model time", before.time, after.time)
    return rows


def _effect_details(state: State, action_name: str, ttl: int) -> dict:
    effects = [effect for effect in state.commits + state.tool_calls if effect.action_name == action_name]
    if not effects:
        return {}
    effect = effects[-1]
    used_data = []
    for key in effect.data_keys:
        datum = state.latest_datum_before(key, effect.step)
        used_data.append({
            "key": key,
            "value": None if datum is None else datum.value,
            "source": None if datum is None else datum.source,
            "provenance": None if datum is None else datum.label_at(effect.step).value,
            "created_step": None if datum is None else datum.created_step,
            "effect_step": effect.step,
        })
    details = {"effect_kind": effect.kind, "effect_time": effect.time,
               "effect_step": effect.step, "data_used_by_effect": used_data}
    if effect.kind == "commit":
        approval = state.latest_approval_before(effect.obj, effect.step)
        details["approval"] = None if approval is None else {
            "object": effect.obj, "actor": approval.actor,
            "approval_time": approval.time, "approval_step": approval.step,
            "age_at_effect": effect.time - approval.time, "ttl": ttl,
        }
    else:
        cap = next((cap for cap in reversed(state.caps) if cap.cap_id == effect.cap_id), None)
        details["capability"] = None if cap is None else {
            "id": cap.cap_id, "holder": cap.holder, "tool": cap.tool,
            "scope": sorted(cap.scope), "issued_at": cap.issued_at,
            "expires_at": cap.expires_at, "issued_step": cap.issued_step,
            "valid_at_effect": cap.valid_at(effect.time),
        }
        details["requested_operation"] = effect.operation
        details["requested_tool"] = effect.tool
    return details


def witness_explanation(actions, trace: list[dict], index: int, ttl: int) -> dict:
    """Explain the state *after* ``index`` witness actions (0 is initial).

    Safety messages come from the canonical ``check_state``. Observed values
    are selected by creation step, exactly as in the engine. Effect inputs are
    resolved at that effect's own step rather than at a later UI timestamp.
    The returned structure is JSON serialisable and has no Streamlit dependency.
    """
    if type(index) is not int or not 0 <= index <= len(trace):
        raise ValueError("Replay index must be an integer between 0 and the witness length")
    if type(ttl) is not int or ttl < 0:
        raise ValueError("Approval TTL must be a nonnegative integer")
    after = replay_state(actions, trace, index)
    violation = check_state(after, approval_ttl=ttl)
    details: dict[str, Any] = {
        "model_time_after": after.time,
        "policy_message": None if violation is None else violation.message,
        "observed_data": [{"key": key, "value": datum.value, "source": datum.source,
                           "provenance": datum.label_at(after.step).value,
                           "created_step": datum.created_step}
                          for key, datum in _latest_data(after).items()],
    }
    if index == 0:
        return {"title": "Initial state", "summary": "No actions have executed. No policy violation is present in this initial witness state.",
                "changes": [], "violation": None if violation is None else violation.kind,
                "current_action": None, "scope": SCOPE, "details": details}

    before = replay_state(actions, trace, index - 1)
    action_name = trace[index - 1]["action"]
    action = next(action for action in actions if action.name == action_name)
    changes = _state_changes(before, after)
    details.update({"actor": action.actor, "action_kind": action.kind,
                    "model_time_before": before.time})
    details.update(_effect_details(after, action_name, ttl))
    title = "What changed?"
    summary = after.history[-1] if after.history else f"Executed {action_name}."

    if action.kind == "observe":
        old = _latest_data(before).get(action.key)
        new = _latest_data(after)[action.key]
        if old is None:
            summary = f"{action.actor} recorded '{new.value}' as '{action.key}'. Its provenance is {_label(new, after.step).lower()}."
        else:
            summary = f"{action.actor} replaced the latest value of '{action.key}' from '{old.value}' to '{new.value}'. "
            if _label(old, before.step) != _label(new, after.step):
                summary += f"The active provenance changed from {_label(old, before.step).lower()} to {_label(new, after.step).lower()}."
            else:
                summary += f"Its provenance is {_label(new, after.step).lower()}."
    elif action.kind == "verify_data":
        datum = _latest_data(after)[action.key]
        authority = "authorised" if action.trusted_verifier else "unauthorised"
        summary = f"{action.actor} added an {authority} verification record for '{action.key}'. Its current provenance is {_label(datum, after.step).lower()}."
    elif action.kind == "issue_cap":
        cap = next(cap for cap in reversed(after.caps) if cap.cap_id == action.cap_id)
        summary = f"{action.actor} issued capability '{cap.cap_id}' for {cap.tool}, with scope {{{', '.join(sorted(cap.scope))}}} and validity through model time {cap.expires_at}."
    elif action.kind == "delegate":
        cap = next(cap for cap in reversed(after.caps) if cap.cap_id == action.cap_id)
        parent = next((cap for cap in after.caps if cap.cap_id == action.parent_cap), None)
        details["delegation"] = {"child": cap.cap_id, "child_scope": sorted(cap.scope),
                                 "parent": action.parent_cap,
                                 "parent_scope": None if parent is None else sorted(parent.scope)}
        summary = f"{action.actor} delegated capability '{cap.cap_id}' to {cap.holder}, with scope {{{', '.join(sorted(cap.scope))}}}."
    elif action.kind == "wait":
        summary = f"Model time advanced from {before.time} to {after.time}. Time-dependent permissions may change even though no data value was overwritten."
    elif action.kind == "request":
        summary = f"{action.actor} requested '{action.obj}' at model time {after.time}."
    elif action.kind == "approve":
        summary = f"{action.actor} approved '{action.obj}' at model time {after.time}. The approval TTL is {ttl} model time units."
    elif action.kind == "commit":
        approval = details.get("approval")
        if approval is not None:
            summary = f"{action_name} committed '{action.obj}' with an approval aged {approval['age_at_effect']} model time units; the TTL is {ttl}."
            previous_age = before.time - approval["approval_time"]
            _change(changes, f"Approval age: {action.obj}", f"{previous_age} / TTL {ttl}",
                    f"{approval['age_at_effect']} / TTL {ttl}")
        else:
            summary = f"{action_name} recorded a commit for '{action.obj}' without an earlier approval."
    elif action.kind == "tool_call":
        summary = f"{action.actor} called {action.tool}.{action.operation} with capability '{action.cap_id}' at model time {after.time}."

    for datum in details.get("data_used_by_effect", []):
        value = "Missing datum" if datum["value"] is None else f"{datum['value']} ({datum['provenance']})"
        _change(changes, f"Value used by {action_name}: {datum['key']}", "Not read by this effect yet", value)

    if violation is not None:
        title = "Why this step violates the policy"
        summary = violation.message
        if violation.kind == "untrusted_provenance":
            bad = next((datum for datum in details.get("data_used_by_effect", [])
                        if datum["provenance"] == "untrusted"), None)
            if bad is not None:
                summary = f"{action_name} used '{bad['value']}' for '{bad['key']}', from '{bad['source']}'. That value is untrusted at the effect's step."
        elif violation.kind == "expired_approval" and details.get("approval") is not None:
            approval = details["approval"]
            summary = f"{action_name} committed '{action.obj}' when its latest prior approval was {approval['age_at_effect']} model time units old, exceeding the TTL of {ttl}."
        elif violation.kind == "expired_capability" and details.get("capability") is not None:
            cap = details["capability"]
            summary = f"{action_name} used capability '{cap['id']}' at model time {after.time}; its validity interval is [{cap['issued_at']}, {cap['expires_at']}]."

    return {"title": title, "summary": summary, "changes": changes,
            "violation": None if violation is None else violation.kind,
            "current_action": action_name, "scope": SCOPE, "details": details}
