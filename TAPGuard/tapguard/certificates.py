"""Independent policy checker: no calls to the game solver.

Policies use the solver's in-memory quotient keys. This checks the game
algorithm independently, but shares operational semantics and fingerprinting.
"""
from .actions import apply
from .model import State
from .explorer import summary_fingerprint as fingerprint
from .properties import check_state
from .wellformed import validate_actions


def check_strategy(actions, coalition, strategy, *, approval_ttl=30,
                   require_progress=True, winner='coalition'):
    validate_actions(actions)
    if winner not in ('coalition', 'orchestrator'):
        raise ValueError('winner must be coalition or orchestrator')
    accepted = set()

    def visit(s, mode):
        node = (fingerprint(s, approval_ttl), mode)
        if node in accepted:
            return True
        if check_state(s, approval_ttl=approval_ttl) is not None:
            return winner == 'coalition'
        options = []
        for a in actions:
            owned = a.actor in coalition
            if owned != (mode in ('A', 'H')):
                continue
            ns = apply(s, a)
            if ns is not None:
                options.append((a.name, ns, 'A' if mode == 'O' else mode))
        if mode == 'A':
            options.append(('pass', s, 'O'))
        elif mode == 'O' and (not options or not require_progress):
            options.append(('halt', s, 'H'))
        if not options:
            return winner == 'orchestrator'
        owned_node = (mode in ('A', 'H')) == (winner == 'coalition')
        if owned_node:
            if node not in strategy:
                return False
            options = [o for o in options if o[0] == strategy[node]]
            # Reject ambiguous reserved labels as well as illegal choices.
            if len(options) != 1:
                return False
        if not all(visit(ns, nm) for _, ns, nm in options):
            return False
        accepted.add(node)
        return True

    return visit(State(), 'A')
