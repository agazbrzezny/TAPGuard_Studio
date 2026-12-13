from __future__ import annotations

"""Cheap schedule-independent checks used as a baseline before symbolic scheduling.

The linter reports declaration-level candidate violations without choosing an
action order.  Some candidates can be unreachable because operational guards
are ignored; exact verification is therefore authoritative.
"""
from dataclasses import dataclass
from typing import Sequence, Tuple
from .actions import Action
from .wellformed import validate_actions

@dataclass(frozen=True)
class StaticFinding:
    kind: str
    action: str
    message: str

def _cap_info(actions: Sequence[Action]):
    creators = {a.cap_id:a for a in actions if a.kind in {"issue_cap","delegate"} and a.cap_id}
    memo = {}
    def rec(cid):
        if cid in memo: return memo[cid]
        a=creators.get(cid)
        if a is None: return None
        if a.kind=="issue_cap":
            out={"creator":a,"holder":a.actor,"tool":a.tool,"scope":a.scope,"depth":3 if a.depth_left is None else a.depth_left,"parent":None}
        else:
            p=rec(a.parent_cap)
            if p is None: return None
            out={"creator":a,"holder":a.delegatee or a.obj,"tool":p["tool"],"scope":a.scope,"depth":a.depth_left if a.depth_left is not None else p["depth"]-1,"parent":p}
        memo[cid]=out; return out
    for cid in creators: rec(cid)
    return memo

def lint(actions: Sequence[Action]) -> Tuple[StaticFinding,...]:
    validate_actions(actions)
    actions=tuple(actions); findings=[]
    reqs=[a for a in actions if a.kind=="request"]
    aps=[a for a in actions if a.kind=="approve"]
    for ap in aps:
        for rq in reqs:
            if rq.obj==ap.obj and rq.actor==ap.actor:
                findings.append(StaticFinding("separation_of_duty",ap.name,f"{ap.actor} requests and approves {ap.obj}"))
    for v in [a for a in actions if a.kind=="verify_data"]:
        if not v.trusted_verifier:
            findings.append(StaticFinding("unauthorized_verifier",v.name,f"{v.actor} is not a trusted verifier"))
    ci=_cap_info(actions)
    for cid,info in ci.items():
        a=info["creator"]
        if info["depth"]<0:
            findings.append(StaticFinding("delegation_depth_exhausted",a.name,f"{cid} has negative depth"))
        pinfo=info["parent"]
        if pinfo is not None:
            if not info["scope"].issubset(pinfo["scope"]):
                findings.append(StaticFinding("scope_escalation",a.name,f"{cid} expands parent scope"))
            if info["depth"]>=pinfo["depth"]:
                findings.append(StaticFinding("delegation_depth_escalation",a.name,f"{cid} does not attenuate depth"))
    for call in [a for a in actions if a.kind=="tool_call"]:
        info=ci.get(call.cap_id)
        if info is None:
            findings.append(StaticFinding("missing_capability",call.name,f"unknown capability {call.cap_id}")); continue
        if info["holder"]!=call.actor:
            findings.append(StaticFinding("capability_holder_mismatch",call.name,"holder mismatch"))
        if info["tool"]!=call.tool:
            findings.append(StaticFinding("capability_tool_mismatch",call.name,"tool mismatch"))
        if call.operation not in info["scope"]:
            findings.append(StaticFinding("unauthorized_operation",call.name,"operation outside scope"))
    # Structural absence can also be established without a schedule.
    approval_objs={a.obj for a in aps}
    for c in [a for a in actions if a.kind=="commit"]:
        if c.obj not in approval_objs:
            findings.append(StaticFinding("missing_approval",c.name,f"no approval action exists for {c.obj}"))
    observed={a.key for a in actions if a.kind=="observe"}
    for e in [a for a in actions if a.kind in {"commit","tool_call"}]:
        for key in e.uses_data:
            if key not in observed:
                findings.append(StaticFinding("missing_provenance",e.name,f"no observation exists for {key}"))
    return tuple(findings)
