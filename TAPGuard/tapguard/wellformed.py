from __future__ import annotations

"""Static well-formedness checks for the TAPGuard finite workflow language.

All public verification/translation entry points call :func:`validate_actions`.
This makes the domain of the source/A-TIIS/SMT correspondence explicit instead
of relying on JSON parsing as an implicit precondition.
"""

from typing import Sequence
from .actions import Action

SUPPORTED_KINDS = frozenset({
    "wait", "request", "approve", "commit", "issue_cap",
    "delegate", "observe", "verify_data", "tool_call",
})


def validate_actions(actions: Sequence[Action]) -> None:
    actions = tuple(actions)
    names = [a.name for a in actions]
    if any(not n for n in names):
        raise ValueError("Action names must be non-empty")
    if len(names) != len(set(names)):
        raise ValueError("Action names must be unique")

    known = set(names)
    for a in actions:
        if a.kind not in SUPPORTED_KINDS:
            raise ValueError(
                f"Unsupported action kind {a.kind!r} for {a.name}; "
                f"supported kinds are {sorted(SUPPORTED_KINDS)}"
            )
        missing = set(a.requires) - known
        if missing:
            raise ValueError(f"Action {a.name} requires unknown actions: {sorted(missing)}")
        if a.name in a.requires:
            raise ValueError(f"Action {a.name} cannot require itself")
        if type(a.delay) is not int or a.delay < 0:
            raise ValueError(f"Action {a.name} must have a non-negative integer delay")
        for flag in ("trusted", "verified", "critical", "trusted_verifier"):
            if type(getattr(a, flag)) is not bool:
                raise ValueError(f"Action {a.name}: {flag} must be boolean")
        if a.kind in {"issue_cap", "delegate"}:
            if not a.cap_id:
                raise ValueError(f"Capability-creating action {a.name} requires cap_id")
            if type(a.ttl) is not int or a.ttl < 0:
                raise ValueError(f"Capability action {a.name} must have non-negative integer ttl")
            if a.depth_left is not None and (type(a.depth_left) is not int or a.depth_left < 0):
                raise ValueError(f"Capability action {a.name} must have depth_left in N when specified")
        if a.kind == "delegate" and not a.parent_cap:
            raise ValueError(f"Delegation {a.name} requires parent_cap")
        if a.kind == "delegate" and not (a.delegatee or a.obj):
            raise ValueError(f"Delegation {a.name} requires delegatee (or legacy obj)")
        if a.kind == "observe" and a.verified:
            raise ValueError(
                f"Action {a.name}: legacy observe.verified=True is outside the formal language; "
                "use an explicit verify_data action and authorize its actor in scenario TrustedVerifiers"
            )
        if a.kind != "verify_data" and a.trusted_verifier:
            raise ValueError(f"compiled trusted_verifier is only meaningful for verify_data ({a.name})")
        if a.critical and a.kind not in {"commit", "tool_call"}:
            raise ValueError(f"critical is only meaningful for commit/tool_call ({a.name})")

    cap_actions = [a for a in actions if a.kind in {"issue_cap", "delegate"}]
    cap_ids = [a.cap_id for a in cap_actions]
    if len(cap_ids) != len(set(cap_ids)):
        raise ValueError("Capability identifiers must be unique")
    cap_set = set(cap_ids)
    for a in cap_actions:
        if a.kind == "delegate" and a.parent_cap not in cap_set:
            raise ValueError(f"Delegation {a.name} refers to unknown parent capability {a.parent_cap}")

    # The explicit `requires` graph is a static causal-prerequisite relation.
    graph = {a.name: tuple(a.requires) for a in actions}
    visiting, done = set(), set()

    def visit(n: str) -> None:
        if n in done:
            return
        if n in visiting:
            raise ValueError("Causal dependency graph contains a cycle")
        visiting.add(n)
        for r in graph[n]:
            visit(r)
        visiting.remove(n)
        done.add(n)

    for n in graph:
        visit(n)

    # Capability parent identifiers form a static forest.
    parents = {a.cap_id: a.parent_cap for a in cap_actions if a.kind == "delegate"}
    for cid in parents:
        seen = set()
        cur = cid
        while cur in parents:
            if cur in seen:
                raise ValueError("Capability parent relation contains a cycle")
            seen.add(cur)
            cur = parents[cur]
