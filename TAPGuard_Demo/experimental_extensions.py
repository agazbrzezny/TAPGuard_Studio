"""Opt-in TAPGuard Studio v4 experiments. TAPGuard R7 engine is unchanged.

Guided repair: faithful adaptation of user-supplied rebuttal experiment E7b.
Super-step scheduler: faithful adaptation of E3 (predicted semantics, NOT a
live LangGraph run). Monitor probability: adaptation of E2.

All safety claims are checked by the canonical exact explorer; guided repair
is not an optimality algorithm. Bounds are UI guardrails, not completeness bounds.
"""
from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from functools import lru_cache

from adapter import add_dependency, parse_and_load, verify
from tapguard.actions import apply
from tapguard.model import State
from tapguard.explorer import explore, summary_fingerprint
from tapguard.properties import check_state
from tapguard.wellformed import validate_actions


def is_bad(s, ttl):
    return check_state(s, approval_ttl=ttl) is not None


def safe_complete_run(actions, ttl):
    n, seen = len(actions), set()

    def dfs(s, path):
        if len(s.executed) == n:
            return path
        key = summary_fingerprint(s, ttl)
        if key in seen:
            return None
        seen.add(key)
        for a in actions:
            ns = apply(s, a)
            if ns is None or is_bad(ns, ttl):
                continue
            found = dfs(ns, path + [a.name])
            if found is not None:
                return found
        return None

    return dfs(State(), [])


def random_monitor_probability(actions, ttl):
    """Exact rational probability under E2's uniform-enabled-action scheduler.

    A pre-effect monitor refuses the first unsafe effect, *rather than executing
    it*. The resulting abort probability measures availability, not risk of
    unsafe effect with monitor enabled.
    """
    memo = {}
    n = len(actions)

    def walk(s):
        key = (summary_fingerprint(s, ttl), bool(s.commits or s.tool_calls))
        if key in memo:
            return memo[key]
        succ = [ns for ns in (apply(s, a) for a in actions) if ns is not None]
        if not succ:
            memo[key] = (Fraction(0), Fraction(0), Fraction(0))
            return memo[key]
        p_abort = p_partial = work = Fraction(0)
        weight = Fraction(1, len(succ))
        for ns in succ:
            if is_bad(ns, ttl):
                p_abort += weight
                if s.commits or s.tool_calls:
                    p_partial += weight
                work += weight * Fraction(len(s.executed), n)
            else:
                a, p, w = walk(ns)
                p_abort += weight * a
                p_partial += weight * p
                work += weight * w
        memo[key] = (p_abort, p_partial, work)
        return memo[key]

    a, p, d = walk(State())
    return {
        'abort_probability': float(a),
        'partial_after_effect_probability': float(p),
        'share_complete_when_refused': float(d / a) if a else 0.0,
        'scheduler': 'uniform choice among enabled actions (exact finite-model calculation)',
        'states_memoized': len(memo),
    }


def critical_path(actions):
    lookup = {a.name: a for a in actions}

    @lru_cache(None)
    def end(name):
        return max((end(req) for req in lookup[name].requires), default=0) + lookup[name].delay

    return max((end(a.name) for a in actions), default=0)


def add_edge_actions(actions, before, after):
    updated = [replace(a, requires=tuple(a.requires) + (before,)) if a.name == after else a for a in actions]
    validate_actions(updated)
    return updated


def all_runs_complete_summary(actions, ttl):
    """E7's check: all maximal runs complete, using summary classes on SAFE states."""
    init = State()
    seen = {summary_fingerprint(init, ttl)}
    stack = [init]
    while stack:
        state = stack.pop()
        succ = [ns for ns in (apply(state, a) for a in actions) if ns is not None]
        if not succ and len(state.executed) < len(actions):
            return False
        for ns in succ:
            key = summary_fingerprint(ns, ttl)
            if key not in seen:
                seen.add(key)
                stack.append(ns)
    return True


def guided_repair(actions, ttl, *, max_edges=12):
    """Counterexample-guided edge addition from E7b, independently rechecked.

    Returns explicit failure if capped; never presents heuristic non-minimum
    as a proven minimum. Accepts only bounded interactive workflows <= 16.
    """
    if len(actions) > 16:
        raise ValueError('Interactive guided repair is limited to 16 actions.')
    validate_actions(actions)
    safe_order = safe_complete_run(actions, ttl)
    if safe_order is None:
        return {'repairable': False, 'found': False, 'reason': 'No safe execution completing every action was found.'}
    positions = {name: i for i, name in enumerate(safe_order)}
    original_cost = critical_path(actions)
    current, added, rounds = list(actions), [], []
    while True:
        result = explore(current, len(current), ttl)
        if result.safe_within_bound:
            break
        if len(added) >= max_edges:
            return {'repairable': True, 'found': False, 'reason': 'Reached the configured repair-edge cap.',
                    'partial_edges': [list(e) for e in added]}
        bad_prefix = list(result.final_state.executed)
        seen_prefix = {name: i for i, name in enumerate(bad_prefix)}
        required = {a.name: set(a.requires) for a in current}
        candidates = [(x, y) for y in bad_prefix for x in safe_order
                      if positions[x] < positions[y] and x not in required[y]
                      and (x not in seen_prefix or seen_prefix[x] > seen_prefix[y])]
        if not candidates:
            return {'repairable': True, 'found': False, 'reason': 'No legal candidate blocks the current bad prefix.'}
        best = None
        for x, y in candidates:
            candidate = add_edge_actions(current, x, y)
            score = (random_monitor_probability(candidate, ttl)['abort_probability'], critical_path(candidate))
            if best is None or score < best[0]:
                best = (score, (x, y), candidate)
        assert best is not None
        score, edge, current = best
        added.append(edge)
        rounds.append({'bad_prefix': bad_prefix, 'edge': list(edge),
                       'monitor_abort_after_edge': score[0], 'critical_path_after_edge': score[1]})
    # E7b deletion pass: remove any edge that is unnecessary for safety.
    for edge in list(added):
        trial = list(actions)
        for x, y in added:
            if (x, y) != edge:
                trial = add_edge_actions(trial, x, y)
        if explore(trial, len(trial), ttl).safe_within_bound:
            added.remove(edge)
    final = list(actions)
    for x, y in added:
        final = add_edge_actions(final, x, y)
    recheck = explore(final, len(final), ttl)
    complete = all_runs_complete_summary(final, ttl) if recheck.safe_within_bound else False
    final_cost = critical_path(final)
    return {'repairable': True, 'found': True,
            'verified_safe_and_goal_preserving': bool(recheck.safe_within_bound and complete),
            'k': len(added), 'edges': [list(e) for e in added],
            'critical_path_before': original_cost, 'critical_path_after': final_cost,
            'relative_cost': (final_cost-original_cost)/original_cost if original_cost else 0.,
            'explored_states_after': recheck.explored_states,
            'safe_complete_order': safe_order,
            'search_rounds': rounds,
            'minimality_proven': False,
            'method': 'E7b counterexample-guided heuristic plus exact safety and completion recheck'}


def apply_repair_cfg(cfg, edges):
    modified = cfg
    for x, y in edges:
        modified = add_dependency(modified, x, y)
    return modified


def bsp_run(actions, ttl):
    """E3 deterministic super-step *model*, not a live framework invocation."""
    if len(actions) > 60:
        raise ValueError('Schedule preview limited to 60 actions.')
    validate_actions(actions)
    order = {a.name: i for i, a in enumerate(actions)}
    state = State()
    completed, trace, groups = set(), [], []
    while True:
        ready = [a for a in actions if a.name not in completed and all(req in completed for req in a.requires)]
        ready.sort(key=lambda a: (a.delay, order[a.name]))
        start = state.time
        previous_delay, progressed = 0, False
        group_events = []
        for action in ready:
            next_state = apply(state, replace(action, delay=action.delay - previous_delay))
            if next_state is None:
                continue  # Guard false, retry in next step as in E3.
            state = next_state
            previous_delay = action.delay
            completed.add(action.name)
            progressed = True
            violation = check_state(state, approval_ttl=ttl)
            event = {'action': action.name, 'actor': action.actor,
                     'completion_time': state.time, 'duration': action.delay,
                     'violation': violation.kind if violation else None}
            trace.append(event)
            group_events.append(event)
            if violation:
                groups.append({'index': len(groups)+1, 'start_time': start, 'events': group_events})
                return {'violation': violation.kind, 'trace': trace, 'groups': groups,
                        'complete': False, 'executed': len(completed),
                        'method': 'E3 predicted super-step semantics (not LangGraph execution)'}
        if group_events:
            groups.append({'index': len(groups)+1, 'start_time': start, 'events': group_events})
        if not progressed:
            return {'violation': None, 'trace': trace, 'groups': groups,
                    'complete': len(completed) == len(actions), 'executed': len(completed),
                    'method': 'E3 predicted super-step semantics (not LangGraph execution)'}


def table_for_bsp(run):
    return [{'Super-step': grp['index'], 'Start': grp['start_time'], 'Action': ev['action'],
             'Actor': ev['actor'], 'Finish': ev['completion_time'],
             'Result': ev['violation'] or 'allowed'}
            for grp in run['groups'] for ev in grp['events']]
