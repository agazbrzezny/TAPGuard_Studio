from __future__ import annotations

"""Polynomial prerequisite-DAG screening.

The screen computes candidate alarms for selected classes; an empty set of
alarms is NOT a safety certificate for the complete policy (for example,
unauthorized verifier execution is checked separately by static_lint):
it enriches the explicit prerequisite relation with structural edges that are
forced when a request/observation is unique, applies latest-approval dominance,
and uses parent-validity slack for delegations.  It is intentionally not an
exact verifier for the full language; candidate alarms are confirmed by the
exact source/SMT semantics.
"""

from dataclasses import dataclass, replace
from typing import Sequence, Tuple

from .actions import Action
from .wellformed import validate_actions


@dataclass(frozen=True)
class DAGFinding:
    kind: str
    action: str
    message: str


def _augmented_actions(actions: Sequence[Action]) -> tuple[Action, ...]:
    """Add only precedence edges implied by structural guards.

    If there is exactly one request for an object, every executable approval of
    that object must follow it.  Likewise, if a data key has exactly one
    observation, every executable verification of that key must follow it.
    """
    actions = tuple(actions)
    requests = [a for a in actions if a.kind == "request"]
    observes = [a for a in actions if a.kind == "observe"]
    out = []
    for a in actions:
        req = list(a.requires)
        if a.kind == "approve":
            rs = [r for r in requests if r.obj == a.obj]
            if len(rs) == 1 and rs[0].name not in req:
                req.append(rs[0].name)
        if a.kind == "verify_data":
            os_ = [o for o in observes if o.key == a.key]
            if len(os_) == 1 and os_[0].name not in req:
                req.append(os_[0].name)
        out.append(replace(a, requires=tuple(req)))
    return tuple(out)


def _closure(actions: Sequence[Action]):
    by_name = {a.name: a for a in actions}
    anc: dict[str, frozenset[str]] = {}

    active: set[str] = set()

    def go(name: str) -> frozenset[str]:
        if name in anc:
            return anc[name]
        if name in active:
            raise ValueError("structural precedence cycle")
        active.add(name)
        out: set[str] = set()
        for parent in by_name[name].requires:
            out.add(parent)
            out.update(go(parent))
        active.remove(name)
        anc[name] = frozenset(out)
        return anc[name]

    for name in by_name:
        go(name)
    desc = {
        name: frozenset(other for other in by_name if name in anc[other])
        for name in by_name
    }
    return by_name, anc, desc


def max_gap_upper_bound(
    actions: Sequence[Action], first: str, last: str, *, guard_cap: int | None = None
) -> int | None:
    """Upper bound on ``T_last - T_first``.

    Without ``guard_cap`` this is exact over linear extensions of the augmented
    prerequisite DAG.  With a parent-validity cap, actions whose individual
    duration already exceeds the cap cannot occur between the endpoints of an
    executable delegation; the resulting sum is finally capped by the guard.
    The result remains a sound upper bound for executable TAPGuard runs.
    """
    actions = tuple(actions)
    by_name, anc, desc = _closure(actions)
    if last in anc[first]:
        return None
    eligible = (
        set(by_name)
        - set(anc[first])
        - {first}
        - set(desc[last])
        - {last}
    )
    if guard_cap is not None:
        eligible = {x for x in eligible if by_name[x].delay <= guard_cap}
    gap = by_name[last].delay + sum(by_name[x].delay for x in eligible)
    return gap if guard_cap is None else min(gap, guard_cap)


def screen(
    actions: Sequence[Action], *, approval_ttl: int = 30,
    trusted_verifiers: Sequence[str] = (),
) -> Tuple[DAGFinding, ...]:
    """Return candidate alarms from the refined polynomial DAG screen.

    Neither an alarm nor the absence of alarms is an exact verdict on the full language.  The screen deliberately
    over-approximates feasible schedules; exact explicit/SMT verification is the
    authority for the full language.
    """
    validate_actions(actions)
    actions = _augmented_actions(tuple(actions))
    try:
        by_name, anc, desc = _closure(actions)
    except ValueError:
        return (DAGFinding("structural_cycle", "",
            "augmented precedence is cyclic; exact verification required"),)
    findings: list[DAGFinding] = []
    tv = frozenset(trusted_verifiers)

    approvals = [a for a in actions if a.kind == "approve"]
    commits = [a for a in actions if a.kind == "commit"]
    observes = [a for a in actions if a.kind == "observe"]
    verifies = [a for a in actions if a.kind == "verify_data"]
    caps = {a.cap_id: a for a in actions if a.kind in {"issue_cap", "delegate"}}

    # Approval existence/freshness.  If multiple approvals are forced before a
    # commit, the latest one has age at most the minimum of their individual
    # upper bounds.
    for c in commits:
        apps = [a for a in approvals if a.obj == c.obj]
        forced = [a for a in apps if a.name in anc[c.name]]
        if not forced:
            findings.append(DAGFinding(
                "missing_approval", c.name,
                f"no approval for {c.obj} is forced before {c.name}",
            ))
        else:
            bounds = [max_gap_upper_bound(actions, a.name, c.name) for a in forced]
            bounds = [b for b in bounds if b is not None]
            if bounds and min(bounds) > approval_ttl:
                findings.append(DAGFinding(
                    "expired_approval", c.name,
                    f"latest forced approval can be at most {min(bounds)} time units old (> {approval_ttl})",
                ))

    # Capability availability/expiry at tool calls.
    for u in [a for a in actions if a.kind == "tool_call"]:
        z = caps.get(u.cap_id)
        if z is None:
            continue
        if z.name not in anc[u.name]:
            findings.append(DAGFinding(
                "missing_capability", u.name,
                f"capability creator {z.name} is not forced before {u.name}",
            ))
        else:
            gap = max_gap_upper_bound(actions, z.name, u.name)
            if gap is not None and gap > z.ttl:
                findings.append(DAGFinding(
                    "expired_capability", u.name,
                    f"DAG relaxation permits capability age up to {gap} > {z.ttl}",
                ))

    # Delegation lifetime.  Parent validity is a structural guard, so the
    # parent->child issue gap cannot exceed the parent TTL.  Individual actions
    # longer than that TTL cannot fit between parent and child in any executable
    # delegation and may be removed from the upper-bound sum.
    for z in [a for a in actions if a.kind == "delegate"]:
        p = caps.get(z.parent_cap)
        if p is None:
            continue
        gap = max_gap_upper_bound(actions, p.name, z.name, guard_cap=p.ttl)
        if gap is not None and gap + z.ttl > p.ttl:
            findings.append(DAGFinding(
                "lifetime_escalation", z.name,
                f"guard-aware DAG bound permits issue gap {gap} with child ttl {z.ttl} > parent ttl {p.ttl}",
            ))

    # Latest-version provenance.  A forced newer trusted observation supersedes
    # an older untrusted one.  Trusted verification forced between an observation
    # and the effect likewise covers that observation.
    for q in [a for a in actions if a.kind in {"commit", "tool_call"} and a.critical]:
        for key in q.uses_data:
            obs = [o for o in observes if o.key == key]
            if not any(o.name in anc[q.name] for o in obs):
                findings.append(DAGFinding(
                    "missing_provenance", q.name,
                    f"no observation for {key} is forced before {q.name}",
                ))
            key_ver = [v for v in verifies if v.key == key]
            for o in obs:
                if o.name in desc[q.name] or o.trusted:
                    continue
                covered = any(
                    v.name in anc[q.name]
                    and o.name in anc[v.name]
                    and v.actor in tv
                    for v in key_ver
                )
                if covered:
                    continue
                superseded = any(
                    o2.trusted
                    and o.name in anc[o2.name]
                    and o2.name in anc[q.name]
                    for o2 in obs
                )
                if superseded:
                    continue
                findings.append(DAGFinding(
                    "untrusted_provenance", q.name,
                    f"untrusted observation {o.name} is not forced to be superseded or trusted-verified",
                ))

    out: list[DAGFinding] = []
    seen = set()
    for f in findings:
        key = (f.kind, f.action)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return tuple(out)
