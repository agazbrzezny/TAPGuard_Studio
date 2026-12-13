from __future__ import annotations

"""Authority-aware Timed Interleaved Interpreted Systems (A-TIIS).

This module is deliberately independent from ``actions.apply`` and
``properties.check_state``.  It is an executable target semantics for the
translation T : TAPGuard -> A-TIIS and therefore serves as a differential
oracle for the source operational semantics.

A-TIIS is presented as an authority-aware interpreted-system layer whose
induced global semantics is a finite-data, duration-labelled interleaved
transition system.  The executable state stores the completed-action sequence
compactly; each agent local progress state is derived from that sequence.  The
model adds finite workflow memory for capabilities, approvals and provenance,
and an atomic macro-step duration Delta(e) attached to each discrete action.

The second point is important: the current TAPGuard source semantics advances
its global time by exactly ``delay`` when an action fires.  A dense-time model with arbitrary time-elapse transitions is therefore not a lossless
drop-in target unless urgency/exact-delay machinery is added.
"""

from collections import deque
from dataclasses import dataclass, replace
from typing import FrozenSet, Iterable, Optional, Sequence, Tuple

from .actions import Action
from .wellformed import validate_actions


@dataclass(frozen=True)
class ATCapability:
    cap_id: str
    owner: str
    holder: str
    tool: str
    scope: FrozenSet[str]
    issued_at: int
    expires_at: int
    depth_left: int
    issued_step: int
    parent: Optional[str] = None

    def valid_at(self, t: int) -> bool:
        return self.issued_at <= t <= self.expires_at


@dataclass(frozen=True)
class ATVerification:
    step: int
    actor: str
    authorized: bool


@dataclass(frozen=True)
class ATDatum:
    key: str
    value: str
    source: str
    base_trusted: bool
    created_at: int
    created_step: int
    verified_at_step: Optional[int] = None
    verified_by: Optional[str] = None
    verifier_authorized: bool = False
    verifications: Tuple[ATVerification, ...] = ()

    def latest_verification_at(self, step: int) -> Optional[ATVerification]:
        vals = [v for v in self.verifications if v.step <= step]
        if vals:
            return max(vals, key=lambda v: v.step)
        if self.verified_at_step is not None and self.verified_at_step <= step:
            return ATVerification(self.verified_at_step, self.verified_by or "", self.verifier_authorized)
        return None

    def acceptable_at(self, step: int) -> bool:
        latest = self.latest_verification_at(step)
        return bool(self.base_trusted or (latest is not None and latest.authorized))


@dataclass(frozen=True)
class ATRequest:
    obj: str
    actor: str
    time: int
    step: int


@dataclass(frozen=True)
class ATApproval:
    obj: str
    actor: str
    time: int
    step: int


@dataclass(frozen=True)
class ATEffect:
    action_name: str
    kind: str
    actor: str
    time: int
    step: int
    obj: str = ""
    delegatee: str = ""
    tool: str = ""
    operation: str = ""
    cap_id: str = ""
    data_keys: Tuple[str, ...] = ()
    critical: bool = False


@dataclass(frozen=True)
class ATIISState:
    time: int = 0
    step: int = 0
    capabilities: Tuple[ATCapability, ...] = ()
    data: Tuple[ATDatum, ...] = ()
    requests: Tuple[ATRequest, ...] = ()
    approvals: Tuple[ATApproval, ...] = ()
    commits: Tuple[ATEffect, ...] = ()
    tool_calls: Tuple[ATEffect, ...] = ()
    trace: Tuple[str, ...] = ()
    done: Tuple[str, ...] = ()

    def advance(self, transition_name: str, event: str, **changes) -> "ATIISState":
        return replace(
            self,
            trace=self.trace + (event,),
            done=self.done + (transition_name,),
            step=self.step + 1,
            **changes,
        )


@dataclass(frozen=True)
class ATIISAction:
    """One translated A-TIIS macro-transition.

    Static fields are copied from a TAPGuard Action.  This makes the translation
    explicit and inspectable instead of silently reusing the source ``Action``
    object in the target transition semantics.
    """

    name: str
    actor: str
    kind: str
    duration: int
    requires: Tuple[str, ...]
    obj: str = ""
    delegatee: str = ""
    tool: str = ""
    operation: str = ""
    scope: FrozenSet[str] = frozenset()
    ttl: int = 0
    depth_left: Optional[int] = None
    parent_cap: str = ""
    cap_id: str = ""
    source: str = ""
    trusted: bool = False
    verified: bool = False
    trusted_verifier: bool = False  # compiled from scenario TrustedVerifiers
    key: str = ""
    value: str = ""
    uses_data: Tuple[str, ...] = ()
    critical: bool = False


@dataclass(frozen=True)
class ATIISModel:
    agents: Tuple[str, ...]
    transitions: Tuple[ATIISAction, ...]
    initial: ATIISState = ATIISState()

    @property
    def by_name(self):
        return {t.name: t for t in self.transitions}


@dataclass(frozen=True)
class ATIISViolation:
    kind: str
    message: str
    trace: Tuple[str, ...]
    state: ATIISState


@dataclass(frozen=True)
class ATIISSearchResult:
    safe_within_bound: bool
    explored_states: int
    violation: Optional[ATIISViolation]
    final_state: Optional[ATIISState] = None


def translate(actions: Sequence[Action]) -> ATIISModel:
    """The executable translation T : TAPGuard -> A-TIIS."""
    validate_actions(actions)
    agents = tuple(sorted({a.actor for a in actions} | {(a.delegatee or a.obj) for a in actions if a.kind == "delegate" and (a.delegatee or a.obj)}))
    transitions = tuple(
        ATIISAction(
            name=a.name,
            actor=a.actor,
            kind=a.kind,
            duration=max(0, a.delay),
            requires=tuple(a.requires),
            obj=a.obj,
            delegatee=a.delegatee,
            tool=a.tool,
            operation=a.operation,
            scope=frozenset(a.scope),
            ttl=a.ttl,
            depth_left=a.depth_left,
            parent_cap=a.parent_cap,
            cap_id=a.cap_id,
            source=a.source,
            trusted=a.trusted,
            verified=a.verified,
            trusted_verifier=a.trusted_verifier,
            key=a.key,
            value=a.value,
            uses_data=tuple(a.uses_data),
            critical=a.critical,
        )
        for a in actions
    )
    return ATIISModel(agents=agents, transitions=transitions)


def local_progress(model: ATIISModel, state: ATIISState):
    """Derived local state ell_a = completed actions owned by agent a.

    The formal A-TIIS presentation includes these local progress components.
    The executable representation does not duplicate them because they are a
    deterministic function of ``state.done`` and the static transition map.
    """
    owner = {t.name: t.actor for t in model.transitions}
    return tuple(
        (a, tuple(e for e in state.done if owner.get(e) == a))
        for a in model.agents
    )


def enabled(state: ATIISState, a: ATIISAction) -> bool:
    if a.name in state.done:
        return False
    if any(r not in state.done for r in a.requires):
        return False

    # Duration belongs to the atomic macro-step.  Structural guards are tested
    # at its completion time, exactly as in TAPGuard's source semantics.
    completion_time = state.time + a.duration

    if a.kind == "request":
        return not any(r.obj == a.obj for r in state.requests)
    if a.kind == "approve":
        return any(r.obj == a.obj for r in state.requests)
    if a.kind == "commit":
        return not any(c.obj == a.obj for c in state.commits)
    if a.kind == "delegate":
        return any(
            c.cap_id == a.parent_cap
            and c.holder == a.actor
            and c.valid_at(completion_time)
            for c in state.capabilities
        )
    if a.kind == "verify_data":
        return any(d.key == a.key for d in state.data)
    return a.kind in {
        "wait", "issue_cap", "observe", "tool_call"
    }


def fire(state: ATIISState, a: ATIISAction) -> Optional[ATIISState]:
    """Independent A-TIIS transition semantics corresponding to source apply()."""
    if not enabled(state, a):
        return None

    t = state.time + a.duration
    next_step = state.step + 1
    prefix = f"t={t}: {a.actor}:{a.kind}"

    if a.kind == "wait":
        return state.advance(a.name, f"{prefix}({a.duration})", time=t)

    if a.kind == "request":
        rec = ATRequest(a.obj, a.actor, t, next_step)
        return state.advance(a.name, f"{prefix}({a.obj})", time=t,
                             requests=state.requests + (rec,))

    if a.kind == "approve":
        rec = ATApproval(a.obj, a.actor, t, next_step)
        return state.advance(a.name, f"{prefix}({a.obj})", time=t,
                             approvals=state.approvals + (rec,))

    if a.kind == "commit":
        rec = ATEffect(
            action_name=a.name, kind="commit", actor=a.actor, time=t,
            step=next_step, obj=a.obj, data_keys=a.uses_data,
            critical=a.critical,
        )
        return state.advance(a.name, f"{prefix}({a.obj})", time=t,
                             commits=state.commits + (rec,))

    if a.kind == "issue_cap":
        depth = 3 if a.depth_left is None else a.depth_left
        cap = ATCapability(
            cap_id=a.cap_id, owner=a.actor, holder=a.actor, tool=a.tool,
            scope=a.scope, issued_at=t, expires_at=t + a.ttl,
            depth_left=depth, issued_step=next_step, parent=None,
        )
        return state.advance(
            a.name, f"{prefix}({a.cap_id},{a.tool},{sorted(a.scope)})",
            time=t, capabilities=state.capabilities + (cap,)
        )

    if a.kind == "delegate":
        parents = [
            c for c in state.capabilities
            if c.cap_id == a.parent_cap and c.holder == a.actor and c.valid_at(t)
        ]
        if not parents:  # defensive; enabled() already checked this
            return None
        p = parents[-1]
        depth = p.depth_left - 1 if a.depth_left is None else a.depth_left
        cap = ATCapability(
            cap_id=a.cap_id, owner=p.owner, holder=(a.delegatee or a.obj), tool=p.tool,
            scope=a.scope, issued_at=t, expires_at=t + a.ttl,
            depth_left=depth, issued_step=next_step, parent=p.cap_id,
        )
        return state.advance(
            a.name, f"{prefix}({a.cap_id}->{a.delegatee or a.obj},{sorted(a.scope)})",
            time=t, capabilities=state.capabilities + (cap,)
        )

    if a.kind == "observe":
        verified_step = next_step if a.verified else None
        datum = ATDatum(
            key=a.key, value=a.value, source=a.source or a.actor,
            base_trusted=a.trusted, created_at=t, created_step=next_step,
            verified_at_step=verified_step,
            verified_by=(a.actor if verified_step is not None else None),
            verifier_authorized=False,
        )
        return state.advance(
            a.name, f"{prefix}({a.key}={a.value},source={datum.source})",
            time=t, data=state.data + (datum,)
        )

    if a.kind == "verify_data":
        candidates = [(i, d) for i, d in enumerate(state.data) if d.key == a.key]
        if not candidates:
            return None
        idx, latest = max(candidates, key=lambda z: z[1].created_step)
        data = list(state.data)
        event = ATVerification(next_step, a.actor, a.trusted_verifier)
        data[idx] = ATDatum(
            key=latest.key, value=latest.value, source=latest.source,
            base_trusted=latest.base_trusted, created_at=latest.created_at,
            created_step=latest.created_step, verified_at_step=next_step,
            verified_by=a.actor, verifier_authorized=a.trusted_verifier,
            verifications=latest.verifications + (event,),
        )
        return state.advance(a.name, f"{prefix}({a.key})", time=t, data=tuple(data))

    if a.kind == "tool_call":
        rec = ATEffect(
            action_name=a.name, kind="tool_call", actor=a.actor, time=t,
            step=next_step, tool=a.tool, operation=a.operation,
            cap_id=a.cap_id, data_keys=a.uses_data,
            critical=a.critical,
        )
        return state.advance(
            a.name, f"{prefix}({a.tool}.{a.operation},cap={a.cap_id})",
            time=t, tool_calls=state.tool_calls + (rec,)
        )

    return None


def _violate(state: ATIISState, kind: str, message: str) -> ATIISViolation:
    return ATIISViolation(kind, message, state.trace, state)


def _request_owner(state: ATIISState, obj: str) -> Optional[str]:
    vals = [r.actor for r in state.requests if r.obj == obj]
    return vals[-1] if vals else None


def _latest_approval_before(state: ATIISState, obj: str, step: int) -> Optional[ATApproval]:
    vals = [a for a in state.approvals if a.obj == obj and a.step < step]
    return max(vals, key=lambda a: a.step) if vals else None


def _latest_datum_before(state: ATIISState, key: str, step: int) -> Optional[ATDatum]:
    vals = [d for d in state.data if d.key == key and d.created_step < step]
    return max(vals, key=lambda d: d.created_step) if vals else None


def _check_provenance(state: ATIISState, effect: ATEffect) -> Optional[ATIISViolation]:
    if not effect.critical:
        return None
    for key in effect.data_keys:
        datum = _latest_datum_before(state, key, effect.step)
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


def check_state(state: ATIISState, *, approval_ttl: int = 30) -> Optional[ATIISViolation]:
    """Independent target-side definitions of the five TAPGuard property classes."""
    # P1: separation of duty.
    for approval in state.approvals:
        if _request_owner(state, approval.obj) == approval.actor:
            return _violate(
                state, "separation_of_duty",
                f"{approval.actor} both requested and approved {approval.obj}",
            )

    # P2: approval existence/freshness + provenance at commits.
    for commit in state.commits:
        approval = _latest_approval_before(state, commit.obj, commit.step)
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

    # P3a: only an explicitly authorized verifier may upgrade provenance.
    for datum in state.data:
        events = datum.verifications
        if not events and datum.verified_at_step is not None:
            events = (ATVerification(datum.verified_at_step, datum.verified_by or "", datum.verifier_authorized),)
        for ev in events:
            if not ev.authorized:
                return _violate(
                    state, "unauthorized_verifier",
                    f"{ev.actor or 'unknown actor'} is not authorized to verify datum '{datum.key}'",
                )

    # P3: capability well-formedness + scope/lifetime/depth attenuation.
    by_id = {c.cap_id: c for c in state.capabilities if c.cap_id}
    for cap in state.capabilities:
        if cap.depth_left < 0:
            return _violate(state, "delegation_depth_exhausted",
                            f"capability {cap.cap_id} has negative remaining delegation depth")
        if cap.expires_at < cap.issued_at:
            return _violate(state, "invalid_capability_time",
                            f"capability {cap.cap_id} expires before issuance")
        if cap.parent:
            parent = by_id.get(cap.parent)
            if parent is None:
                return _violate(state, "orphan_delegation",
                                f"capability {cap.cap_id} has missing parent {cap.parent}")
            if not cap.scope.issubset(parent.scope):
                return _violate(
                    state, "scope_escalation",
                    f"{cap.cap_id} expands scope {sorted(cap.scope)} beyond "
                    f"parent {sorted(parent.scope)}",
                )
            if cap.expires_at > parent.expires_at:
                return _violate(state, "lifetime_escalation",
                                f"{cap.cap_id} outlives parent {parent.cap_id}")
            if cap.depth_left >= parent.depth_left:
                return _violate(state, "delegation_depth_escalation",
                                f"{cap.cap_id} does not attenuate delegation depth")

    # P4: tool authorization.
    for call in state.tool_calls:
        cap = by_id.get(call.cap_id)
        if cap is None or cap.issued_step >= call.step:
            return _violate(
                state, "missing_capability",
                f"{call.actor} called {call.tool}.{call.operation} without "
                f"a prior capability {call.cap_id}",
            )
        if cap.holder != call.actor:
            return _violate(state, "capability_holder_mismatch",
                            f"capability {cap.cap_id} is held by {cap.holder}, not {call.actor}")
        if cap.tool != call.tool:
            return _violate(state, "capability_tool_mismatch",
                            f"capability {cap.cap_id} is for {cap.tool}, not {call.tool}")
        if call.operation not in cap.scope:
            return _violate(state, "unauthorized_operation",
                            f"operation {call.operation} is outside scope of {cap.cap_id}")
        if not cap.valid_at(call.time):
            return _violate(state, "expired_capability",
                            f"capability {cap.cap_id} is invalid at t={call.time}")
        v = _check_provenance(state, call)
        if v:
            return v

    return None


def fingerprint(s: ATIISState):
    return (
        s.time, s.capabilities, s.data, s.requests, s.approvals,
        s.commits, s.tool_calls, frozenset(s.done),
    )


def explore(model: ATIISModel, bound: int, approval_ttl: int = 30) -> ATIISSearchResult:
    init = model.initial
    q = deque([init])
    seen = {fingerprint(init)}
    explored = 0
    last = init
    while q:
        state = q.popleft()
        last = state
        explored += 1
        violation = check_state(state, approval_ttl=approval_ttl)
        if violation:
            return ATIISSearchResult(False, explored, violation, state)
        if state.step >= bound:
            continue
        for tr in model.transitions:
            ns = fire(state, tr)
            if ns is None:
                continue
            fp = fingerprint(ns)
            if fp not in seen:
                seen.add(fp)
                q.append(ns)
    return ATIISSearchResult(True, explored, None, last)


def execute_nominal(model: ATIISModel, bound: int, approval_ttl: int = 30) -> ATIISSearchResult:
    state = model.initial
    explored = 1
    for tr in model.transitions[:bound]:
        ns = fire(state, tr)
        if ns is None:
            raise ValueError(f"A-TIIS nominal transition '{tr.name}' is not enabled after {list(state.done)}")
        state = ns
        explored += 1
        violation = check_state(state, approval_ttl=approval_ttl)
        if violation:
            return ATIISSearchResult(False, explored, violation, state)
    return ATIISSearchResult(True, explored, None, state)


def reachable_states(model: ATIISModel, bound: int) -> Tuple[ATIISState, ...]:
    """All distinct target states, without stopping at policy violations."""
    init = model.initial
    q = deque([init])
    seen = {fingerprint(init): init}
    while q:
        state = q.popleft()
        if state.step >= bound:
            continue
        for tr in model.transitions:
            ns = fire(state, tr)
            if ns is None:
                continue
            fp = fingerprint(ns)
            if fp not in seen:
                seen[fp] = ns
                q.append(ns)
    return tuple(seen.values())
