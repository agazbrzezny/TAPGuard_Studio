"""Polynomial decision procedure for the single-record fragment (paper, Theorem 3).

A well-formed scenario is in the *single-record fragment* if
  (a) every object has at most one request, one approval and one commit action,
  (b) every data key has at most one observe action, and
  (c) after computing the statically executable least fixed point E*, every
      executable delegation d whose parent capability is created by c has
      validity slack U*(c, d) <= ttl(c), where U* is the prerequisite gap bound
      of Proposition 1 on G* = G+[E*].

The least fixed point removes guard cycles and all their dependants before the
slack test.  In the fragment no structural guard can ever disable an enabled
action, so runs are exactly prefixes of linear extensions of G*, and every
predicate instance reduces to an ancestor test or a maximal gap.  The procedure
is O(|E|^3).
"""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from .actions import Action
from .wellformed import validate_actions


class NotInFragment(ValueError):
    pass


def _index(actions: Sequence[Action]):
    by = {a.name: a for a in actions}
    per_obj = defaultdict(lambda: defaultdict(list))
    obs = defaultdict(list)
    creator = {}
    for a in actions:
        if a.kind in ("request", "approve", "commit"):
            per_obj[a.obj][a.kind].append(a)
        if a.kind == "observe":
            obs[a.key].append(a)
        if a.kind in ("issue_cap", "delegate") and a.cap_id:
            creator[a.cap_id] = a
    return by, per_obj, obs, creator


def _guard_source(a: Action, per_obj, obs, creator) -> Tuple[Optional[str], bool]:
    """(name of the record-creating action the guard needs, statically possible?)"""
    if a.kind == "approve":
        rs = per_obj[a.obj]["request"]
        return (rs[0].name if rs else None), bool(rs)
    if a.kind == "verify_data":
        os_ = obs[a.key]
        return (os_[0].name if os_ else None), bool(os_)
    if a.kind == "delegate":
        c = creator.get(a.parent_cap)
        return (c.name if c else None), c is not None
    return None, True


def _holder(c: Action) -> str:
    return c.actor if c.kind == "issue_cap" else (c.delegatee or c.obj)


def _static_cap(actions: Sequence[Action], creator):
    """Static depth and tool of every capability, following the reference semantics."""
    depth: Dict[str, int] = {}
    tool: Dict[str, str] = {}

    def get(cid: str):
        if cid in depth:
            return depth[cid], tool[cid]
        c = creator[cid]
        if c.kind == "issue_cap":
            depth[cid] = 3 if c.depth_left is None else c.depth_left
            tool[cid] = c.tool
        else:
            pd, pt = get(c.parent_cap)
            depth[cid] = pd - 1 if c.depth_left is None else c.depth_left
            tool[cid] = pt
        return depth[cid], tool[cid]

    for cid, c in creator.items():
        if c.kind == "issue_cap" or c.parent_cap in creator:
            get(cid)
    return depth, tool


class _Graph:
    def __init__(self, actions: Sequence[Action], nodes: Set[str], edges: Dict[str, Set[str]]):
        self.by = {a.name: a for a in actions}
        self.nodes = nodes
        succ = {n: {m for m in edges.get(n, ()) if m in nodes} for n in nodes}
        self.desc: Dict[str, Set[str]] = {}
        for n in nodes:
            seen, stack = set(), [n]
            while stack:
                x = stack.pop()
                for y in succ[x]:
                    if y not in seen:
                        seen.add(y)
                        stack.append(y)
            self.desc[n] = seen
        self.anc = {n: {m for m in nodes if n in self.desc[m]} for n in nodes}

    def gap(self, a: str, c: str) -> int:
        """Maximal completion-time gap T_c - T_a (Proposition 1); requires c not before a."""
        mid = self.nodes - self.anc[a] - {a} - self.desc[c] - {c}
        return self.by[c].delay + sum(self.by[f].delay for f in mid)


def _edges(actions: Sequence[Action], per_obj, obs, creator) -> Dict[str, Set[str]]:
    edges: Dict[str, Set[str]] = defaultdict(set)
    for a in actions:
        for r in a.requires:
            edges[r].add(a.name)
        src, _ok = _guard_source(a, per_obj, obs, creator)
        if src is not None:
            edges[src].add(a.name)
    return edges




def _preds(edges: Dict[str, Set[str]]) -> Dict[str, Set[str]]:
    preds: Dict[str, Set[str]] = defaultdict(set)
    for u, vs in edges.items():
        for v in vs:
            preds[v].add(u)
    return preds


def _static_executable(actions: Sequence[Action], per_obj, obs, creator,
                       edges: Dict[str, Set[str]]) -> Set[str]:
    """Least fixed point E* used by Theorem 3 before any timing-slack test."""
    preds = _preds(edges)
    R: Set[str] = set()
    changed = True
    while changed:
        changed = False
        for a in actions:
            if a.name in R:
                continue
            _src, possible = _guard_source(a, per_obj, obs, creator)
            if a.kind == "delegate" and possible:
                possible = _holder(creator[a.parent_cap]) == a.actor
            if possible and preds[a.name] <= R:
                R.add(a.name)
                changed = True
    return R

def fragment_membership(actions: Sequence[Action]) -> Tuple[bool, str]:
    """Return (member?, reason) for the single-record fragment."""
    validate_actions(actions)
    by, per_obj, obs, creator = _index(actions)
    for x, kinds in per_obj.items():
        for k, lst in kinds.items():
            if len(lst) > 1:
                return False, f"several {k} actions on object {x}"
    for k, lst in obs.items():
        if len(lst) > 1:
            return False, f"several observations of key {k}"
    edges = _edges(actions, per_obj, obs, creator)
    R = _static_executable(actions, per_obj, obs, creator, edges)
    g = _Graph(actions, R, edges)
    assert all(n not in g.desc[n] for n in R)            # least fixed point excludes cycles
    for d in actions:
        if d.kind == "delegate" and d.name in R and d.parent_cap in creator:
            c = creator[d.parent_cap]
            assert c.name in R                           # creator -> delegation is a guard edge
            if g.gap(c.name, d.name) > c.ttl:
                return False, f"delegation {d.name} lacks validity slack"
    return True, "single-record fragment"


def decide_single_record(actions: Sequence[Action], approval_ttl: int = 30) -> Tuple[bool, str]:
    """Decide TG-Violation on the fragment. Returns (safe, reason of the first violation found)."""
    member, why = fragment_membership(actions)
    if not member:
        raise NotInFragment(why)
    by, per_obj, obs, creator = _index(actions)
    edges = _edges(actions, per_obj, obs, creator)
    R = _static_executable(actions, per_obj, obs, creator, edges)
    g = _Graph(actions, R, edges)
    depth, tool = _static_cap(actions, creator)

    def before_always(x: Optional[Action], q: Action) -> bool:
        return x is not None and x.name in R and x.name in g.anc[q.name]

    for a in actions:
        if a.name not in R:
            continue
        if a.kind == "approve":
            r = per_obj[a.obj]["request"][0]
            if r.actor == a.actor:
                return False, "separation_of_duty"
        if a.kind == "commit":
            aps = per_obj[a.obj]["approve"]
            ap = aps[0] if aps else None
            if not before_always(ap, a):
                return False, "missing_approval"
            if g.gap(ap.name, a.name) > approval_ttl:
                return False, "expired_approval"
        if a.kind in ("issue_cap", "delegate"):
            if depth.get(a.cap_id, 0) < 0:
                return False, "delegation_depth_exhausted"
            if a.kind == "delegate":
                c = creator[a.parent_cap]
                if not a.scope <= c.scope:
                    return False, "scope_escalation"
                if depth[a.cap_id] >= depth[c.cap_id]:
                    return False, "delegation_depth_escalation"
                if g.gap(c.name, a.name) > c.ttl - a.ttl:
                    return False, "lifetime_escalation"
        if a.kind == "tool_call":
            c = creator.get(a.cap_id)
            if not before_always(c, a):
                return False, "missing_capability"
            if _holder(c) != a.actor:
                return False, "capability_holder_mismatch"
            if tool[c.cap_id] != a.tool:
                return False, "capability_tool_mismatch"
            if a.operation not in c.scope:
                return False, "scope_violation"
            if g.gap(c.name, a.name) > c.ttl:
                return False, "expired_capability"
        if a.kind == "verify_data" and not a.trusted_verifier:
            return False, "unauthorized_verifier"
        if a.kind in ("commit", "tool_call") and a.critical:
            for k in a.uses_data:
                o = obs[k][0] if obs[k] else None
                if not before_always(o, a):
                    return False, "missing_provenance"
                if not o.trusted and not any(
                        v.kind == "verify_data" and v.key == k and v.name in R and v.name in g.anc[a.name]
                        for v in actions):
                    return False, "untrusted_provenance"
    return True, "safe"
