from __future__ import annotations
from typing import Optional
from .model import EffectRecord, State, Violation


def _violate(state: State, kind: str, message: str) -> Violation:
    return Violation(kind, message, state.history, state)


def _check_provenance(state: State, effect: EffectRecord) -> Optional[Violation]:
    if not effect.critical:
        return None
    for key in effect.data_keys:
        datum = state.latest_datum_before(key, effect.step)
        if datum is None:
            return _violate(
                state, "missing_provenance",
                f"{effect.kind} '{effect.action_name}' uses missing datum '{key}'",
            )
        if not datum.acceptable_at(effect.step):
            return _violate(
                state, "untrusted_provenance",
                f"{effect.kind} '{effect.action_name}' depends on "
                f"untrusted/unverified datum '{key}' from '{datum.source}'",
            )
    return None


def check_state(state: State, *, approval_ttl: int = 30) -> Optional[Violation]:
    """Return the first violated TAPGuard invariant in deterministic order."""
    # Separation of duty.
    for approval in state.approvals:
        requester = state.request_owner(approval.obj)
        if requester == approval.actor:
            return _violate(
                state, "separation_of_duty",
                f"{approval.actor} both requested and approved {approval.obj}",
            )

    # Every commit is checked at the commit's own step and timestamp.
    for commit in state.commits:
        approval = state.latest_approval_before(commit.obj, commit.step)
        if approval is None:
            return _violate(
                state, "missing_approval",
                f"{commit.actor} committed {commit.obj} without prior approval",
            )
        age = commit.time - approval.time
        if age > approval_ttl:
            return _violate(
                state, "expired_approval",
                f"approval for {commit.obj} is {age} time units old at commit "
                f"(limit {approval_ttl})",
            )
        v = _check_provenance(state, commit)
        if v:
            return v

    # Explicit verification is security-relevant: only a verifier that is
    # authorized by the scenario policy may upgrade provenance to VERIFIED.
    for datum in state.data:
        events = datum.verifications
        if not events and datum.verified_at_step is not None:
            from .model import VerificationRecord
            events = (VerificationRecord(datum.verified_at_step, datum.verified_by or "", datum.verifier_authorized),)
        for ev in events:
            if not ev.authorized:
                return _violate(
                    state, "unauthorized_verifier",
                    f"{ev.actor or 'unknown actor'} is not authorized to verify datum '{datum.key}'",
                )

    # Capability well-formedness and attenuation.
    by_id = {c.cap_id: c for c in state.caps if c.cap_id}
    for cap in state.caps:
        if cap.depth_left < 0:
            return _violate(
                state, "delegation_depth_exhausted",
                f"capability {cap.cap_id} has negative remaining delegation depth",
            )
        if cap.expires_at < cap.issued_at:
            return _violate(
                state, "invalid_capability_time",
                f"capability {cap.cap_id} expires before issuance",
            )
        if cap.parent:
            parent = by_id.get(cap.parent)
            if parent is None:
                return _violate(
                    state, "orphan_delegation",
                    f"capability {cap.cap_id} has missing parent {cap.parent}",
                )
            if not cap.scope.issubset(parent.scope):
                return _violate(
                    state, "scope_escalation",
                    f"{cap.cap_id} expands scope {sorted(cap.scope)} beyond "
                    f"parent {sorted(parent.scope)}",
                )
            if cap.expires_at > parent.expires_at:
                return _violate(
                    state, "lifetime_escalation",
                    f"{cap.cap_id} outlives parent {parent.cap_id}",
                )
            if cap.depth_left >= parent.depth_left:
                return _violate(
                    state, "delegation_depth_escalation",
                    f"{cap.cap_id} does not attenuate delegation depth",
                )

    # Tool calls are proposed effects; authorization is checked as a property.
    for call in state.tool_calls:
        cap = by_id.get(call.cap_id)
        if cap is None or cap.issued_step >= call.step:
            return _violate(
                state, "missing_capability",
                f"{call.actor} called {call.tool}.{call.operation} without "
                f"a prior capability {call.cap_id}",
            )
        if cap.holder != call.actor:
            return _violate(
                state, "capability_holder_mismatch",
                f"capability {cap.cap_id} is held by {cap.holder}, not {call.actor}",
            )
        if cap.tool != call.tool:
            return _violate(
                state, "capability_tool_mismatch",
                f"capability {cap.cap_id} is for {cap.tool}, not {call.tool}",
            )
        if call.operation not in cap.scope:
            return _violate(
                state, "unauthorized_operation",
                f"operation {call.operation} is outside scope of {cap.cap_id}",
            )
        if not cap.valid_at(call.time):
            return _violate(
                state, "expired_capability",
                f"capability {cap.cap_id} is invalid at t={call.time}",
            )
        v = _check_provenance(state, call)
        if v:
            return v

    return None
