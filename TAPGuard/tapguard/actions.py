from __future__ import annotations
from dataclasses import dataclass
from typing import FrozenSet, Optional, Tuple
from .model import (
    ApprovalRecord,
    Capability,
    Datum,
    VerificationRecord,
    EffectRecord,
    RequestRecord,
    State,
)


@dataclass(frozen=True)
class Action:
    name: str
    actor: str
    kind: str
    obj: str = ""
    delegatee: str = ""  # explicit target holder for delegate; obj remains legacy alias
    delay: int = 0
    tool: str = ""
    operation: str = ""
    scope: FrozenSet[str] = frozenset()
    ttl: int = 0
    depth_left: Optional[int] = None
    parent_cap: str = ""
    cap_id: str = ""
    source: str = ""
    trusted: bool = False
    verified: bool = False  # legacy; rejected by well-formedness for observe
    trusted_verifier: bool = False  # compiled from scenario policy TrustedVerifiers; do not set in JSON
    key: str = ""
    value: str = ""
    uses_data: Tuple[str, ...] = ()
    critical: bool = False
    requires: Tuple[str, ...] = ()


def apply(state: State, a: Action) -> Optional[State]:
    """Apply one action according to TAPGuard's operational semantics.

    `requires` is the direct causal predecessor set. Each action may execute at
    most once. Security-policy violations are generally *not* transition guards:
    malformed scope/lifetime/tool use is allowed to execute and is reported by
    properties.py. Structural preconditions needed to define an action (e.g. a
    delegation parent exists and is held by the delegator) remain enabling guards.
    """
    if any(r not in state.executed for r in a.requires):
        return None
    if a.name in state.executed:
        return None

    t = state.time + max(0, a.delay)
    next_step = state.step + 1
    prefix = f"t={t}: {a.actor}:{a.kind}"

    if a.kind == "wait":
        return state.with_history(f"{prefix}({max(0, a.delay)})", action_name=a.name, time=t)

    if a.kind == "request":
        if any(r.obj == a.obj for r in state.requests):
            return None
        rec = RequestRecord(a.obj, a.actor, t, next_step)
        return state.with_history(
            f"{prefix}({a.obj})", action_name=a.name, time=t,
            requests=state.requests + (rec,),
        )

    if a.kind == "approve":
        if not any(r.obj == a.obj for r in state.requests):
            return None
        rec = ApprovalRecord(a.obj, a.actor, t, next_step)
        return state.with_history(
            f"{prefix}({a.obj})", action_name=a.name, time=t,
            approvals=state.approvals + (rec,),
        )

    if a.kind == "commit":
        if any(c.obj == a.obj for c in state.commits):
            return None
        rec = EffectRecord(
            action_name=a.name, kind="commit", actor=a.actor, time=t,
            step=next_step, obj=a.obj, data_keys=a.uses_data,
            critical=a.critical,
        )
        return state.with_history(
            f"{prefix}({a.obj})", action_name=a.name, time=t,
            commits=state.commits + (rec,),
        )

    if a.kind == "issue_cap":
        depth = 3 if a.depth_left is None else a.depth_left
        cap = Capability(
            cap_id=a.cap_id, owner=a.actor, holder=a.actor, tool=a.tool,
            scope=a.scope, issued_at=t, expires_at=t + a.ttl,
            depth_left=depth, issued_step=next_step, parent=None,
        )
        return state.with_history(
            f"{prefix}({a.cap_id},{a.tool},{sorted(a.scope)})",
            action_name=a.name, time=t, caps=state.caps + (cap,),
        )

    if a.kind == "delegate":
        parents = [
            c for c in state.caps
            if c.cap_id == a.parent_cap and c.holder == a.actor and c.valid_at(t)
        ]
        if not parents:
            return None
        p = parents[-1]
        depth = p.depth_left - 1 if a.depth_left is None else a.depth_left
        # Scope/lifetime/depth attenuation is deliberately *not* enforced here;
        # malformed proposed delegations remain reachable and are reported.
        cap = Capability(
            cap_id=a.cap_id, owner=p.owner, holder=(a.delegatee or a.obj), tool=p.tool,
            scope=a.scope, issued_at=t, expires_at=t + a.ttl,
            depth_left=depth, issued_step=next_step, parent=p.cap_id,
        )
        return state.with_history(
            f"{prefix}({a.cap_id}->{a.delegatee or a.obj},{sorted(a.scope)})",
            action_name=a.name, time=t, caps=state.caps + (cap,),
        )

    if a.kind == "observe":
        verified_step = next_step if a.verified else None
        d = Datum(
            key=a.key, value=a.value, source=a.source or a.actor,
            base_trusted=a.trusted, created_at=t, created_step=next_step,
            verified_at_step=verified_step, verified_by=(a.actor if verified_step is not None else None),
            verifier_authorized=False,
        )
        return state.with_history(
            f"{prefix}({a.key}={a.value},source={d.source})",
            action_name=a.name, time=t, data=state.data + (d,),
        )

    if a.kind == "verify_data":
        candidates = [(i, d) for i, d in enumerate(state.data) if d.key == a.key]
        if not candidates:
            return None
        idx, latest = max(candidates, key=lambda z: z[1].created_step)
        ds = list(state.data)
        event = VerificationRecord(next_step, a.actor, a.trusted_verifier)
        ds[idx] = Datum(
            key=latest.key, value=latest.value, source=latest.source,
            base_trusted=latest.base_trusted, created_at=latest.created_at,
            created_step=latest.created_step, verified_at_step=next_step,
            verified_by=a.actor, verifier_authorized=a.trusted_verifier,
            verifications=latest.verifications + (event,),
        )
        return state.with_history(
            f"{prefix}({a.key})", action_name=a.name, time=t, data=tuple(ds),
        )

    if a.kind == "tool_call":
        rec = EffectRecord(
            action_name=a.name, kind="tool_call", actor=a.actor, time=t,
            step=next_step, tool=a.tool, operation=a.operation,
            cap_id=a.cap_id, data_keys=a.uses_data,
            critical=a.critical,
        )
        return state.with_history(
            f"{prefix}({a.tool}.{a.operation},cap={a.cap_id})",
            action_name=a.name, time=t, tool_calls=state.tool_calls + (rec,),
        )

    return None
