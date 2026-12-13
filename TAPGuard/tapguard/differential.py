from __future__ import annotations

"""Differential validation between TAPGuard source semantics and A-TIIS."""

from collections import deque
from dataclasses import dataclass
from typing import Dict, Sequence, Tuple

from .actions import Action, apply
from .model import State
from .properties import check_state as source_check
from .explorer import fingerprint as source_fingerprint
from .wellformed import validate_actions
from .atiis import (
    ATIISModel, ATIISState, check_state as target_check, fire,
    fingerprint as target_fingerprint, local_progress, translate,
)


@dataclass(frozen=True)
class DifferentialReport:
    traces_equal: bool
    properties_equal: bool
    source_states: int
    target_states: int
    source_trace_signatures: int
    target_trace_signatures: int
    mismatch: str = ""


def _source_states(actions: Sequence[Action], bound: int) -> Tuple[State, ...]:
    init = State()
    q = deque([init])
    seen = {source_fingerprint(init): init}
    while q:
        s = q.popleft()
        if s.step >= bound:
            continue
        for a in actions:
            ns = apply(s, a)
            if ns is None:
                continue
            fp = source_fingerprint(ns)
            if fp not in seen:
                seen[fp] = ns
                q.append(ns)
    return tuple(seen.values())


def _target_states(model: ATIISModel, bound: int) -> Tuple[ATIISState, ...]:
    init = model.initial
    q = deque([init])
    seen = {target_fingerprint(init): init}
    while q:
        s = q.popleft()
        if s.step >= bound:
            continue
        for a in model.transitions:
            ns = fire(s, a)
            if ns is None:
                continue
            fp = target_fingerprint(ns)
            if fp not in seen:
                seen[fp] = ns
                q.append(ns)
    return tuple(seen.values())


def _source_signature(s: State):
    return (
        s.executed, s.time,
        tuple((r.obj, r.actor, r.time, r.step) for r in s.requests),
        tuple((a.obj, a.actor, a.time, a.step) for a in s.approvals),
        tuple((c.cap_id,c.owner,c.holder,c.tool,tuple(sorted(c.scope)),c.issued_at,c.expires_at,c.depth_left,c.issued_step,c.parent) for c in s.caps),
        tuple((d.key,d.value,d.source,d.base_trusted,d.created_at,d.created_step,d.verified_at_step,d.verified_by,d.verifier_authorized,tuple((v.step,v.actor,v.authorized) for v in d.verifications)) for d in s.data),
        tuple((e.action_name,e.kind,e.actor,e.time,e.step,e.obj,e.tool,e.operation,e.cap_id,e.data_keys,e.critical) for e in s.commits),
        tuple((e.action_name,e.kind,e.actor,e.time,e.step,e.obj,e.tool,e.operation,e.cap_id,e.data_keys,e.critical) for e in s.tool_calls),
    )


def _target_signature(s: ATIISState):
    return (
        s.done, s.time,
        tuple((r.obj, r.actor, r.time, r.step) for r in s.requests),
        tuple((a.obj, a.actor, a.time, a.step) for a in s.approvals),
        tuple((c.cap_id,c.owner,c.holder,c.tool,tuple(sorted(c.scope)),c.issued_at,c.expires_at,c.depth_left,c.issued_step,c.parent) for c in s.capabilities),
        tuple((d.key,d.value,d.source,d.base_trusted,d.created_at,d.created_step,d.verified_at_step,d.verified_by,d.verifier_authorized,tuple((v.step,v.actor,v.authorized) for v in d.verifications)) for d in s.data),
        tuple((e.action_name,e.kind,e.actor,e.time,e.step,e.obj,e.tool,e.operation,e.cap_id,e.data_keys,e.critical) for e in s.commits),
        tuple((e.action_name,e.kind,e.actor,e.time,e.step,e.obj,e.tool,e.operation,e.cap_id,e.data_keys,e.critical) for e in s.tool_calls),
    )


def compare(actions: Sequence[Action], bound: int, approval_ttl: int = 30) -> DifferentialReport:
    validate_actions(actions)
    model = translate(actions)
    ss = _source_states(actions, bound)
    ts = _target_states(model, bound)
    smap: Dict[tuple, State] = {_source_signature(s): s for s in ss}
    tmap: Dict[tuple, ATIISState] = {_target_signature(s): s for s in ts}
    if set(smap) != set(tmap):
        only_s = list(set(smap) - set(tmap))[:1]
        only_t = list(set(tmap) - set(smap))[:1]
        return DifferentialReport(
            False, False, len(ss), len(ts), len(smap), len(tmap),
            f"trace/state mismatch; source-only={only_s!r}; target-only={only_t!r}",
        )

    actor_of = {a.name: a.actor for a in actions}
    source_lp = lambda st: tuple(
        (a, tuple(e for e in st.executed if actor_of.get(e) == a))
        for a in model.agents
    )
    for sig in smap:
        if source_lp(smap[sig]) != local_progress(model, tmap[sig]):
            return DifferentialReport(
                True, False, len(ss), len(ts), len(smap), len(tmap),
                f"local-state mismatch at {sig[0]}",
            )
        sv = source_check(smap[sig], approval_ttl=approval_ttl)
        tv = target_check(tmap[sig], approval_ttl=approval_ttl)
        sk = None if sv is None else sv.kind
        tk = None if tv is None else tv.kind
        if sk != tk:
            return DifferentialReport(
                True, False, len(ss), len(ts), len(smap), len(tmap),
                f"property mismatch at {sig[0]}: source={sk}, target={tk}",
            )
    return DifferentialReport(True, True, len(ss), len(ts), len(smap), len(tmap), "")
