from __future__ import annotations

"""Orchestration game over the TAPGuard quotient state space.

The exact backends answer ``is some executable schedule unsafe?``.  This module
answers the strategic multi-agent question ``which coalition can force a policy
violation against every scheduling choice of the orchestrator?``.  Actions of a
coalition ``C`` are controlled by that coalition; the remaining actions are
controlled by the orchestrator.

Game arena.  Nodes are pairs ``(F(s), mode)`` where ``F`` is the quotient
fingerprint used by the explicit explorer and ``mode`` selects whose turn it is:

  ``A``  coalition node: execute one enabled coalition action, or pass to ``O``;
  ``O``  orchestrator node: execute one enabled controllable action and return
         to ``A``; if no such action exists, continue to ``H``.  If
         ``require_progress=False``, halting is an additional orchestrator move;
  ``H``  halted node: the orchestrator has no (or has declined a) move and the
         coalition may still execute enabled coalition actions.

Play starts in ``A``.  A state violating a TAPGuard predicate is an immediate
coalition win; a terminal safe node is an orchestrator win.  The arena is finite
and acyclic because every action is single-use and the pass/halt mode changes do
not create a cycle without consuming an action.
"""

from dataclasses import dataclass, replace
from itertools import combinations
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

from tapguard.actions import Action, apply
from tapguard.explorer import fingerprint, summary_fingerprint
from tapguard.model import State
from tapguard.properties import check_state
from tapguard.wellformed import validate_actions

A_NODE, O_NODE, H_NODE, R_NODE = "A", "O", "H", "R"


@dataclass
class GameResult:
    coalition_wins: bool
    nodes: int
    # One representative bad play consistent with the winning coalition policy.
    # It is not, by itself, a certificate of forceability because O nodes branch
    # universally; ``coalition_strategy`` is the policy object for that purpose.
    witness: Tuple[str, ...]
    # Winning coalition choices at reachable A/H nodes when coalition_wins=True.
    # Values are action names or ``pass``.  Keys are quotient-game nodes.
    coalition_strategy: Dict[Tuple, str]
    # Winning orchestrator choices at O nodes encountered while proving that the
    # coalition loses.  Values are action names or ``halt``.
    strategy: Dict[Tuple, str]


def solve(
    actions: Sequence[Action],
    coalition: FrozenSet[str],
    approval_ttl: int = 30,
    require_progress: bool = True,
    idle: str = "halt",
) -> GameResult:
    """Decide whether ``coalition`` can force a policy violation.

    With ``require_progress`` (default) the orchestrator must schedule an
    enabled controllable action whenever one exists: it chooses the order of
    its actions, not whether the declared workflow continues.  With
    ``require_progress=False`` the orchestrator may also halt at an O node even
    when a controllable action is enabled.

    ``idle`` fixes what happens when the orchestrator has no enabled action at a
    hand-over.  ``"halt"`` (default, as in the paper) enters the irreversible
    mode ``H``.  ``"resume"`` is the robustness variant: control returns to the
    coalition in mode ``R``, where it must execute an action (after which
    ordinary alternation resumes, so orchestrator actions enabled later are
    still scheduled) or the play ends.
    """
    if idle not in ("halt", "resume"):
        raise ValueError("idle must be 'halt' or 'resume'")
    validate_actions(actions)
    controllable = [a for a in actions if a.actor not in coalition]
    uncontrollable = [a for a in actions if a.actor in coalition]

    memo: Dict[Tuple, bool] = {}
    witness: Dict[Tuple, Tuple[str, ...]] = {}
    coalition_strategy: Dict[Tuple, str] = {}
    orchestrator_strategy: Dict[Tuple, str] = {}

    def node(s: State, mode: str) -> Tuple:
        return (summary_fingerprint(s, approval_ttl), mode)

    def coalition_wins(s: State, mode: str) -> bool:
        key = node(s, mode)
        if key in memo:
            return memo[key]

        # The arena is acyclic.  The provisional value only protects against an
        # accidental implementation-level re-entry if a future semantics change
        # violates that invariant.
        memo[key] = False

        if check_state(s, approval_ttl=approval_ttl) is not None:
            memo[key] = True
            witness[key] = tuple(s.executed)
            return True

        if mode in (A_NODE, H_NODE, R_NODE):
            # OR node: one successful coalition action is sufficient.
            next_mode = A_NODE if mode == R_NODE else mode
            for a in uncontrollable:
                ns = apply(s, a)
                if ns is None:
                    continue
                if coalition_wins(ns, next_mode):
                    memo[key] = True
                    coalition_strategy[key] = a.name
                    witness[key] = witness.get(node(ns, next_mode), tuple(ns.executed))
                    return True

            if mode == A_NODE and coalition_wins(s, O_NODE):
                memo[key] = True
                coalition_strategy[key] = "pass"
                witness[key] = witness.get(node(s, O_NODE), tuple(s.executed))
                return True

            memo[key] = False
            return False

        # O node: an AND node from the coalition's perspective.  The coalition
        # wins only if every legal orchestrator response leads to a coalition win.
        options: List[Tuple[Optional[Action], State, str]] = []
        for a in controllable:
            ns = apply(s, a)
            if ns is not None:
                options.append((a, ns, A_NODE))
        if not options:
            options.append((None, s, R_NODE if idle == "resume" else H_NODE))
        elif not require_progress:
            options.append((None, s, H_NODE))

        for act, ns, nmode in options:
            if not coalition_wins(ns, nmode):
                memo[key] = False
                orchestrator_strategy[key] = act.name if act is not None else "halt"
                return False

        memo[key] = True
        # Keep a representative bad continuation for diagnostics.  Since all O
        # responses lose, choosing the first branch is safe for a sample trace.
        _, ns, nmode = options[0]
        witness[key] = witness.get(node(ns, nmode), tuple(ns.executed))
        return True

    init = State()
    wins = coalition_wins(init, A_NODE)
    return GameResult(
        coalition_wins=wins,
        nodes=len(memo),
        witness=witness.get(node(init, A_NODE), ()) if wins else (),
        coalition_strategy=dict(coalition_strategy) if wins else {},
        strategy={} if wins else dict(orchestrator_strategy),
    )


def minimal_subversive_coalitions(
    actions: Sequence[Action],
    approval_ttl: int = 30,
    max_size: Optional[int] = None,
    require_progress: bool = True,
    idle: str = "halt",
) -> Tuple[Tuple[FrozenSet[str], ...], int]:
    """Enumerate all inclusion-minimal coalitions that can force a violation.

    Coalition winning is monotone under the progress semantics.  Consequently,
    minimal winning coalitions form an antichain and upward enumeration can skip
    every candidate containing an already known winner.
    """
    agents = sorted({a.actor for a in actions})
    limit = len(agents) if max_size is None else min(max_size, len(agents))
    minimal: List[FrozenSet[str]] = []
    games = 0
    for size in range(0, limit + 1):
        for combo in combinations(agents, size):
            c = frozenset(combo)
            if any(m <= c for m in minimal):
                continue
            games += 1
            if solve(actions, c, approval_ttl, require_progress, idle).coalition_wins:
                minimal.append(c)
    return tuple(minimal), games


def single_edge_repairs(
    actions: Sequence[Action],
    approval_ttl: int = 30,
    *, goals: FrozenSet[str] = frozenset(),
) -> Tuple[Tuple[str, str], ...]:
    """Extra prerequisite edges ``a -> b`` that make exact reachability safe.

    A candidate is accepted only if it removes every reachable violation *and*
    preserves workflow progress: every original action remains reachable in the
    patched system and the maximum number of actions executable along one run is
    unchanged.  Thus the routine searches for static serialisation repairs, not
    for vacuous repairs that simply disable part of the workflow.
    This legacy profile is existential. With nonempty ``goals``, additionally
    require every maximal structural execution to complete all goal actions.
    """
    from tapguard.explorer import explore

    validate_actions(actions)
    names = [a.name for a in actions]
    if not goals <= set(names):
        raise ValueError("unknown goal action")
    index = {n: i for i, n in enumerate(names)}
    original_reachable, original_max = _reachability_profile(actions)

    repairs: List[Tuple[str, str]] = []
    for a_name in names:
        for b_name in names:
            if a_name == b_name:
                continue
            b = actions[index[b_name]]
            if a_name in b.requires:
                continue

            patched = list(actions)
            patched[index[b_name]] = _with_extra_requirement(b, a_name)
            try:
                validate_actions(patched)
            except ValueError:
                # Adding a prerequisite may create a cycle; this candidate is
                # not a well-formed workflow and can be rejected locally.
                continue
            # Fail loudly on ANY exact-checker error.  A verifier failure is not
            # evidence that this candidate edge cannot repair the workflow.
            res = explore(patched, len(patched), approval_ttl)
            if not res.safe_within_bound:
                continue

            patched_reachable, patched_max = _reachability_profile(patched)
            if (patched_reachable == original_reachable and
                    patched_max == original_max and
                    (not goals or all_maximal_runs_complete(patched, goals))):
                repairs.append((a_name, b_name))
    return tuple(repairs)


def _with_extra_requirement(action: Action, extra: str) -> Action:
    return replace(action, requires=tuple(action.requires) + (extra,))


def _reachability_profile(actions: Sequence[Action]) -> Tuple[FrozenSet[str], int]:
    """Return actions reachable somewhere and maximum executed-prefix length.

    This deliberately distinguishes two notions that the earlier helper merged:
    per-action reachability and existence of a long execution.  A repair must
    preserve both profiles relative to the original workflow.
    """
    validate_actions(actions)
    reachable = set()
    max_completed = 0
    init = State()
    frontier = [init]
    seen = {fingerprint(init)}
    while frontier:
        s = frontier.pop()
        reachable.update(s.executed)
        max_completed = max(max_completed, len(s.executed))
        for a in actions:
            ns = apply(s, a)
            if ns is None:
                continue
            fp = fingerprint(ns)
            if fp not in seen:
                seen.add(fp)
                frontier.append(ns)
    return frozenset(reachable), max_completed


def all_maximal_runs_complete(actions, goals):
    """Check universal completion; unlike safety exploration, do not stop at bad."""
    validate_actions(actions)
    if not set(goals) <= {a.name for a in actions}:
        raise ValueError("unknown goal action")
    pending = [State()]
    seen = set()
    while pending:
        state = pending.pop()
        key = fingerprint(state)
        if key in seen:
            continue
        seen.add(key)
        successors = [ns for a in actions if (ns := apply(state, a)) is not None]
        if not successors and not set(goals) <= set(state.executed):
            return False
        pending.extend(successors)
    return True
