from __future__ import annotations

"""Bridge from the A-TIIS target semantics to TAPGuard's SMT-BMC backend.

The Python SMT backend uses a schedule-level encoding of the same finite,
single-use macro-step semantics.  This bridge is retained for differential
validation and interoperability experiments; the main verifier can compile the
validated TAPGuard action representation directly to schedule constraints.

A legacy dense-time NTA backend would require explicit exact-duration support
(e.g. urgency or suitable invariants) before it could preserve this semantics.
"""

from dataclasses import dataclass
from pathlib import Path
import json
from typing import Tuple

from .actions import Action
from .atiis import ATIISAction, ATIISModel


def lower_action(t: ATIISAction) -> Action:
    return Action(
        name=t.name, actor=t.actor, kind=t.kind, obj=t.obj, delegatee=t.delegatee, delay=t.duration,
        tool=t.tool, operation=t.operation, scope=t.scope, ttl=t.ttl,
        depth_left=t.depth_left, parent_cap=t.parent_cap, cap_id=t.cap_id,
        source=t.source, trusted=t.trusted, verified=t.verified, trusted_verifier=t.trusted_verifier, key=t.key,
        value=t.value, uses_data=t.uses_data, critical=t.critical,
        requires=t.requires,
    )


def lower_to_bmc_actions(model: ATIISModel) -> Tuple[Action, ...]:
    """Semantics-preserving lowering from A-TIIS macro-transitions to BMC actions."""
    return tuple(lower_action(t) for t in model.transitions)


def verify_with_smt(model: ATIISModel, bound: int, approval_ttl: int = 30):
    """Invoke the existing TAPGuard SMT-BMC encoder on the translated model."""
    from .z3_backend import verify_smt
    return verify_smt(lower_to_bmc_actions(model), bound, approval_ttl)


def export_backend_manifest(model: ATIISModel, path: str | Path) -> Path:
    """Write a machine-readable contract for an external NTA/SMT adapter.

    It captures exactly the information a legacy backend adapter must preserve:
    action identity, direct causal predecessors, exact macro duration and static
    payload.  An NTA adapter may consume this only if it can enforce exact duration
    (e.g. urgency/invariants); otherwise it must reject the model.
    """
    p = Path(path)
    obj = {
        "format": "tapguard-atiis-bmc-bridge-v1",
        "time_semantics": "atomic_exact_action_duration",
        "requires_exact_duration_support": True,
        "agents": list(model.agents),
        "transitions": [
            {
                "name": t.name,
                "actor": t.actor,
                "kind": t.kind,
                "duration": t.duration,
                "requires": list(t.requires),
                "obj": t.obj,
                "delegatee": t.delegatee,
                "tool": t.tool,
                "operation": t.operation,
                "scope": sorted(t.scope),
                "ttl": t.ttl,
                "depth_left": t.depth_left,
                "parent_cap": t.parent_cap,
                "cap_id": t.cap_id,
                "source": t.source,
                "trusted": t.trusted,
                "verified": t.verified,
                "trusted_verifier": t.trusted_verifier,
                "key": t.key,
                "value": t.value,
                "uses_data": list(t.uses_data),
                "critical": t.critical,
            }
            for t in model.transitions
        ],
    }
    p.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return p


def verify_with_smtlib(model: ATIISModel, bound: int, approval_ttl: int = 30):
    """Run the translated A-TIIS model through the SMT-LIB/libZ3 BMC path."""
    from .smtlib_backend import verify_smtlib
    return verify_smtlib(lower_to_bmc_actions(model), bound, approval_ttl)
