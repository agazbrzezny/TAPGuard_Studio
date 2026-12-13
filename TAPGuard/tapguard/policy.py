"""Trusted-manifest admission and serialized, pre-effect enforcement.

The manifest must arrive through a separate authenticated channel. This module
performs no cryptographic authentication. Callbacks must implement certified
atomic actions and return only after the effect has completed.
"""
import json
from pathlib import Path
from threading import RLock
from .io import load_scenario
from .actions import apply
from .model import State
from .properties import check_state
from .wellformed import validate_actions


def load_certified_scenario(proposal_path, manifest_path):
    proposal = json.loads(Path(proposal_path).read_text())
    manifest = json.loads(Path(manifest_path).read_text())
    if manifest.get('schema') != 'tapguard-policy-1':
        raise ValueError('unsupported trusted manifest')
    certified = manifest['scenario']
    ptop = {k: v for k, v in proposal.items() if k != 'actions'}
    ctop = {k: v for k, v in certified.items() if k != 'actions'}
    if ptop != ctop:
        raise ValueError('proposal changes certified policy')
    def index(rows):
        result = {a['name']: a for a in rows}
        if len(result) != len(rows):
            raise ValueError('duplicate action')
        return result
    pa, ca = index(proposal['actions']), index(certified['actions'])
    if pa.keys() != ca.keys():
        raise ValueError('proposal changes certified action set')
    for name, actual in pa.items():
        original = ca[name]
        if ({k: v for k, v in actual.items() if k != 'requires'} !=
                {k: v for k, v in original.items() if k != 'requires'}):
            raise ValueError('proposal changes certified payload')
        if not set(original.get('requires', ())) <= set(actual.get('requires', ())):
            raise ValueError('proposal removes certified prerequisite')
    return load_scenario(proposal_path)


class Monitor:
    def __init__(self, actions, approval_ttl=30):
        validate_actions(actions)
        self.actions = {a.name: a for a in actions}
        self.approval_ttl = approval_ttl
        self.state = State()
        self.failed = False
        self._busy = False
        self._lock = RLock()

    def execute(self, name, callback):
        with self._lock:
            if self.failed or self._busy:
                raise RuntimeError('monitor failed or callback reentry')
            ns = apply(self.state, self.actions[name])
            if ns is None:
                raise ValueError('action is disabled')
            if check_state(ns, approval_ttl=self.approval_ttl) is not None:
                # A denied policy transition is a terminal monitor failure.
                # Fail closed before invoking the external callback.
                self.failed = True
                raise ValueError('policy violation: effect refused')
            self._busy = True
            try:
                result = callback()
            except BaseException:
                self.failed = True
                raise
            finally:
                self._busy = False
            self.state = ns
            return result
