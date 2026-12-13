from __future__ import annotations
from collections import deque
from dataclasses import dataclass
from typing import Optional, Sequence
from .actions import Action, apply
from .model import State, Violation
from .properties import check_state
from .wellformed import validate_actions


@dataclass
class SearchResult:
    safe_within_bound: bool
    explored_states: int
    violation: Optional[Violation]
    final_state: Optional[State] = None


def fingerprint(s: State):
    """Order-forgetting quotient F(s), retained for the A-TIIS differential.

    F forgets only the order of completed action names.  Every record keeps its
    absolute step, so F merges little beyond permutations of record-free waits.
    """
    return (
        s.time, s.caps, s.data, s.requests, s.approvals,
        s.commits, s.tool_calls, frozenset(s.executed),
    )


def summary_fingerprint(s: State, approval_ttl: int = 30):
    """Summary quotient sigma(s) used by the explorer and the game.

    Every predicate instance is trigger-local and persistent: its truth value is
    fixed when the triggering record is created, and records created later carry
    strictly larger steps.  For the future of a *safe* state it therefore
    suffices to keep: the completed-action set (which also determines the time),
    the requester of each requested object, the time of the latest approval per
    object, the committed objects, each capability's (holder, tool, scope,
    expiry, depth) and, per data key, whether the latest datum is acceptable.
    The leading bad bit keeps bad and safe states apart; bad states are never
    expanded by the explorer and are terminal in the game.  It MUST be computed
    with the scenario's approval TTL (a development bug used the default).
    """
    bad = check_state(s, approval_ttl=approval_ttl) is not None
    latest_approval = {}
    for a in s.approvals:            # appended in step order
        latest_approval[a.obj] = a.time
    latest_datum = {}
    for d in s.data:
        cur = latest_datum.get(d.key)
        if cur is None or d.created_step > cur.created_step:
            latest_datum[d.key] = d
    nxt = s.step + 1
    return (
        bad,
        s.time,
        frozenset(s.executed),
        frozenset((r.obj, r.actor) for r in s.requests),
        frozenset(latest_approval.items()),
        frozenset(c.obj for c in s.commits),
        frozenset((c.cap_id, c.holder, c.tool, c.scope, c.expires_at, c.depth_left)
                  for c in s.caps),
        frozenset((k, d.acceptable_at(nxt)) for k, d in latest_datum.items()),
    )


QUOTIENTS = {"summary": summary_fingerprint, "order": fingerprint}


def explore(
    actions: Sequence[Action], bound: int, approval_ttl: int = 30,
    quotient: str = "summary",
) -> SearchResult:
    """Breadth-first exploration of all enabled action interleavings up to bound.

    Since each action executes at most once and direct `requires` edges must have
    executed first, every explored sequence is a prefix of a linear extension of
    the scenario's causal dependency relation (assuming an acyclic dependency
    graph). No partial-order reduction is applied in this reference backend.
    """
    validate_actions(actions)
    if quotient == "summary":
        key = lambda st: summary_fingerprint(st, approval_ttl)
    else:
        key = QUOTIENTS[quotient]
    init = State()
    q = deque([init])
    seen = {key(init)}
    explored = 0
    last = init
    while q:
        s = q.popleft()
        last = s
        explored += 1
        v = check_state(s, approval_ttl=approval_ttl)
        if v:
            return SearchResult(False, explored, v, s)
        if s.step >= bound:
            continue
        for a in actions:
            ns = apply(s, a)
            if ns is None:
                continue
            fp = key(ns)
            if fp not in seen:
                seen.add(fp)
                q.append(ns)
    return SearchResult(True, explored, None, last)


def execute_nominal(
    actions: Sequence[Action], bound: int, approval_ttl: int = 30
) -> SearchResult:
    """Execute the scenario's listed nominal order, up to `bound` actions."""
    validate_actions(actions)
    s = State()
    explored = 1
    for a in actions[:bound]:
        ns = apply(s, a)
        if ns is None:
            raise ValueError(
                f"Nominal action '{a.name}' is not enabled after {list(s.executed)}"
            )
        s = ns
        explored += 1
        v = check_state(s, approval_ttl=approval_ttl)
        if v:
            return SearchResult(False, explored, v, s)
    return SearchResult(True, explored, None, s)
