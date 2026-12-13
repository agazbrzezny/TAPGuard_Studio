"""Schedule-level bounded SMT encoding for TAPGuard.

The encoding is extensionally aligned with the single-use action operational
semantics in actions.py.  Install `z3-solver` to execute it.  Counterexample
models are decoded to an action order and replayed through the explicit
semantics so that the concrete Violation object is produced by the same
property checker used by explorer.py.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Dict, Optional, Sequence
from .actions import Action, apply
from .model import State, Violation
from .properties import check_state
from .wellformed import validate_actions


def z3_available() -> bool:
    try:
        import z3  # noqa: F401
        return True
    except ImportError:
        return False


@dataclass
class SMTResult:
    safe_within_bound: bool
    violation: Optional[Violation]
    schedule: tuple[str, ...] = ()


def _z3():
    try:
        import z3
        return z3
    except ImportError as e:
        raise RuntimeError("Install z3-solver to use the SMT backend") from e


def _cap_creators(actions: Sequence[Action]):
    return {a.cap_id: a for a in actions if a.kind in {"issue_cap", "delegate"} and a.cap_id}


def _static_cap(actions: Sequence[Action], cap_id: str, memo=None):
    """Return static holder/tool/scope/depth expression recipe for one capability."""
    memo = {} if memo is None else memo
    if cap_id in memo:
        return memo[cap_id]
    creators = _cap_creators(actions)
    a = creators.get(cap_id)
    if a is None:
        return None
    if a.kind == "issue_cap":
        result = {
            "creator": a,
            "owner": a.actor,
            "holder": a.actor,
            "tool": a.tool,
            "scope": a.scope,
            "depth_spec": ("const", 3 if a.depth_left is None else a.depth_left),
            "parent": None,
        }
    else:
        p = _static_cap(actions, a.parent_cap, memo)
        if p is None:
            return None
        depth_spec = ("const", a.depth_left) if a.depth_left is not None else ("parent_minus_one", a.parent_cap)
        result = {
            "creator": a,
            "owner": p["owner"],
            "holder": (a.delegatee or a.obj),
            "tool": p["tool"],
            "scope": a.scope,
            "depth_spec": depth_spec,
            "parent": a.parent_cap,
        }
    memo[cap_id] = result
    return result


def build_solver(actions: Sequence[Action], bound: int, approval_ttl: int = 30):
    z3 = _z3()
    if bound < 0:
        raise ValueError("bound must be non-negative")
    actions = tuple(actions)
    validate_actions(actions)
    n = len(actions)
    by_name = {a.name: a for a in actions}
    idx = {a.name: i for i, a in enumerate(actions)}
    pos = {a.name: z3.Int(f"pos_{i}_{a.name}") for i, a in enumerate(actions)}
    tm = {a.name: z3.Int(f"time_{i}_{a.name}") for i, a in enumerate(actions)}
    ex = {a.name: pos[a.name] >= 0 for a in actions}
    s = z3.Solver()

    # Position domain and unique occupied positions.
    for a in actions:
        s.add(pos[a.name] >= -1, pos[a.name] < bound)
        s.add(tm[a.name] >= 0)
    for i, a in enumerate(actions):
        for b in actions[i + 1:]:
            s.add(z3.Implies(z3.And(ex[a.name], ex[b.name]), pos[a.name] != pos[b.name]))

    # Occupied positions form a prefix 0..m-1.
    for p in range(1, bound):
        has_p = z3.Or([z3.And(ex[a.name], pos[a.name] == p) for a in actions]) if actions else z3.BoolVal(False)
        has_prev = z3.Or([z3.And(ex[a.name], pos[a.name] == p - 1) for a in actions]) if actions else z3.BoolVal(False)
        s.add(z3.Implies(has_p, has_prev))

    # Time is the cumulative non-negative delay of actions up to a's position.
    for a in actions:
        cumulative = z3.Sum([
            z3.If(z3.And(ex[b.name], pos[b.name] <= pos[a.name]), max(0, b.delay), 0)
            for b in actions
        ]) if actions else z3.IntVal(0)
        s.add(z3.Implies(ex[a.name], tm[a.name] == cumulative))

    # Direct causal requirements.
    for a in actions:
        for r in a.requires:
            if r not in by_name:
                s.add(z3.Not(ex[a.name]))
            else:
                s.add(z3.Implies(ex[a.name], z3.And(ex[r], pos[r] < pos[a.name])))

    # Operational enabling: request/commit uniqueness and approve requires request.
    requests = [a for a in actions if a.kind == "request"]
    approvals = [a for a in actions if a.kind == "approve"]
    commits = [a for a in actions if a.kind == "commit"]
    observes = [a for a in actions if a.kind == "observe"]
    verifies = [a for a in actions if a.kind == "verify_data"]
    tool_calls = [a for a in actions if a.kind == "tool_call"]

    for group in (requests, commits):
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if a.obj == b.obj:
                    s.add(z3.Not(z3.And(ex[a.name], ex[b.name])))

    for a in approvals:
        prior = [z3.And(ex[r.name], pos[r.name] < pos[a.name]) for r in requests if r.obj == a.obj]
        s.add(z3.Implies(ex[a.name], z3.Or(prior) if prior else z3.BoolVal(False)))

    for v in verifies:
        prior = [z3.And(ex[o.name], pos[o.name] < pos[v.name]) for o in observes if o.key == v.key]
        s.add(z3.Implies(ex[v.name], z3.Or(prior) if prior else z3.BoolVal(False)))

    # Capability construction expressions.
    creators = _cap_creators(actions)
    cap_info = {cid: _static_cap(actions, cid) for cid in creators}

    def issued(cid):
        info = cap_info[cid]
        return tm[info["creator"].name]

    def expires(cid):
        info = cap_info[cid]
        return tm[info["creator"].name] + info["creator"].ttl

    def depth(cid):
        info = cap_info[cid]
        tag, val = info["depth_spec"]
        if tag == "const":
            return z3.IntVal(val)
        return depth(val) - 1

    # Structural enabling of delegate, matching apply(): parent exists, is prior,
    # held by actor, and valid at delegation time.
    for a in [x for x in actions if x.kind == "delegate"]:
        p = cap_info.get(a.parent_cap)
        if p is None:
            s.add(z3.Not(ex[a.name]))
            continue
        pc = p["creator"]
        structural = z3.And(
            ex[pc.name], pos[pc.name] < pos[a.name],
            z3.BoolVal(p["holder"] == a.actor),
            issued(a.parent_cap) <= tm[a.name],
            tm[a.name] <= expires(a.parent_cap),
        )
        s.add(z3.Implies(ex[a.name], structural))

    # Violation predicates. These are evaluated over action positions and then
    # the resulting schedule is replayed through check_state for exact decoding.
    bad = []

    # Separation of duty.
    for ap in approvals:
        for rq in requests:
            if rq.obj == ap.obj and rq.actor == ap.actor:
                bad.append(z3.And(ex[ap.name], ex[rq.name], pos[rq.name] < pos[ap.name]))

    # Approval existence/freshness at each commit.
    for c in commits:
        prior_aps = [a for a in approvals if a.obj == c.obj]
        prior = [z3.And(ex[a.name], pos[a.name] < pos[c.name]) for a in prior_aps]
        if not prior:
            bad.append(ex[c.name])
        else:
            has_prior = z3.Or(prior)
            bad.append(z3.And(ex[c.name], z3.Not(has_prior)))
            latest_cases = []
            for a in prior_aps:
                later = [
                    z3.And(ex[b.name], pos[a.name] < pos[b.name], pos[b.name] < pos[c.name])
                    for b in prior_aps if b.name != a.name
                ]
                is_latest = z3.And(
                    ex[a.name], pos[a.name] < pos[c.name],
                    z3.Not(z3.Or(later)) if later else z3.BoolVal(True),
                )
                latest_cases.append(z3.And(is_latest, tm[c.name] - tm[a.name] > approval_ttl))
            bad.append(z3.And(ex[c.name], z3.Or(latest_cases)))

    # Verification authority.
    for v in verifies:
        if not v.trusted_verifier:
            bad.append(ex[v.name])

    # Capability creation and attenuation.
    for cid, info in cap_info.items():
        a = info["creator"]
        bad.append(z3.And(ex[a.name], depth(cid) < 0))
        bad.append(z3.And(ex[a.name], expires(cid) < issued(cid)))
        if info["parent"]:
            pid = info["parent"]
            p = cap_info.get(pid)
            if p is None:
                continue
            bad.append(z3.And(ex[a.name], z3.BoolVal(not info["scope"].issubset(p["scope"]))))
            bad.append(z3.And(ex[a.name], expires(cid) > expires(pid)))
            bad.append(z3.And(ex[a.name], depth(cid) >= depth(pid)))

    # Tool-call authorization.
    for call in tool_calls:
        info = cap_info.get(call.cap_id)
        if info is None:
            bad.append(ex[call.name])
        else:
            ca = info["creator"]
            bad.append(z3.And(ex[call.name], z3.Not(z3.And(ex[ca.name], pos[ca.name] < pos[call.name]))))
            if info["holder"] != call.actor:
                bad.append(ex[call.name])
            if info["tool"] != call.tool:
                bad.append(ex[call.name])
            if call.operation not in info["scope"]:
                bad.append(ex[call.name])
            bad.append(z3.And(ex[call.name], z3.Or(tm[call.name] < issued(call.cap_id), tm[call.name] > expires(call.cap_id))))

    # Share the latest-verification predicate across observations.
    effects = [a for a in actions if a.kind in {"commit", "tool_call"} and a.critical]
    for eff in effects:
        for key in dict.fromkeys(eff.uses_data):
            obs = [o for o in observes if o.key == key]
            vs = [v for v in verifies if v.key == key]
            latest_v = {}
            for v in vs:
                later = [z3.And(ex[w.name], pos[v.name] < pos[w.name],
                                 pos[w.name] < pos[eff.name]) for w in vs if w != v]
                latest_v[v.name] = z3.And(ex[v.name], pos[v.name] < pos[eff.name],
                                         z3.Not(z3.Or(later)))
            acceptable_latest = []
            for o in obs:
                newer = [z3.And(ex[q.name], pos[o.name] < pos[q.name],
                                pos[q.name] < pos[eff.name]) for q in obs if q != o]
                latest = z3.And(ex[o.name], pos[o.name] < pos[eff.name],
                                z3.Not(z3.Or(newer)))
                verified = [z3.And(latest_v[v.name], pos[o.name] < pos[v.name],
                                   z3.BoolVal(v.trusted_verifier)) for v in vs]
                acceptable_latest.append(z3.And(latest,
                    z3.Or(z3.BoolVal(o.trusted), z3.Or(verified))))
            bad.append(z3.And(ex[eff.name], z3.Not(z3.Or(acceptable_latest))))

    s.add(z3.Or(bad) if bad else z3.BoolVal(False))
    return s, pos, tm


def verify_smt(actions: Sequence[Action], bound: int, approval_ttl: int = 30) -> SMTResult:
    z3 = _z3()
    solver, pos, _tm = build_solver(actions, bound, approval_ttl)
    ans = solver.check()
    if ans == z3.unsat:
        return SMTResult(True, None, ())
    if ans != z3.sat:
        raise RuntimeError(f"SMT solver returned {ans}")
    m = solver.model()
    scheduled = []
    by_name = {a.name: a for a in actions}
    for a in actions:
        p = m.eval(pos[a.name], model_completion=True).as_long()
        if p >= 0:
            scheduled.append((p, a.name))
    scheduled.sort()
    order = tuple(name for _, name in scheduled)

    state = State()
    violation = None
    for name in order:
        ns = apply(state, by_name[name])
        if ns is None:
            raise AssertionError(f"SMT schedule is not executable at action {name}: {order}")
        state = ns
        violation = check_state(state, approval_ttl=approval_ttl)
        if violation:
            break
    if violation is None:
        raise AssertionError(f"SMT model did not replay to a violation: {order}")
    return SMTResult(False, violation, order)
