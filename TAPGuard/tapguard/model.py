from __future__ import annotations
from dataclasses import dataclass, replace
from enum import Enum
from typing import FrozenSet, Optional, Tuple


class ProvenanceLabel(str, Enum):
    UNTRUSTED = "untrusted"
    TRUSTED = "trusted"
    VERIFIED = "verified"


@dataclass(frozen=True)
class Capability:
    cap_id: str
    owner: str
    holder: str
    tool: str
    scope: FrozenSet[str]
    issued_at: int
    expires_at: int
    depth_left: int
    issued_step: int
    parent: Optional[str] = None

    def valid_at(self, t: int) -> bool:
        return self.issued_at <= t <= self.expires_at


@dataclass(frozen=True)
class VerificationRecord:
    step: int
    actor: str
    authorized: bool


@dataclass(frozen=True)
class Datum:
    key: str
    value: str
    source: str
    base_trusted: bool
    created_at: int
    created_step: int
    verified_at_step: Optional[int] = None
    verified_by: Optional[str] = None
    verifier_authorized: bool = False
    verifications: Tuple[VerificationRecord, ...] = ()

    def latest_verification_at(self, step: int) -> Optional[VerificationRecord]:
        vals = [v for v in self.verifications if v.step <= step]
        if vals:
            return max(vals, key=lambda v: v.step)
        if self.verified_at_step is not None and self.verified_at_step <= step:
            return VerificationRecord(self.verified_at_step, self.verified_by or "", self.verifier_authorized)
        return None

    def label_at(self, step: int) -> ProvenanceLabel:
        latest = self.latest_verification_at(step)
        if latest is not None and latest.authorized:
            return ProvenanceLabel.VERIFIED
        if self.base_trusted:
            return ProvenanceLabel.TRUSTED
        return ProvenanceLabel.UNTRUSTED

    def acceptable_at(self, step: int) -> bool:
        return self.label_at(step) in {ProvenanceLabel.TRUSTED, ProvenanceLabel.VERIFIED}


@dataclass(frozen=True)
class RequestRecord:
    obj: str
    actor: str
    time: int
    step: int


@dataclass(frozen=True)
class ApprovalRecord:
    obj: str
    actor: str
    time: int
    step: int


@dataclass(frozen=True)
class EffectRecord:
    action_name: str
    kind: str
    actor: str
    time: int
    step: int
    obj: str = ""
    tool: str = ""
    operation: str = ""
    cap_id: str = ""
    data_keys: Tuple[str, ...] = ()
    critical: bool = False


@dataclass(frozen=True)
class State:
    time: int = 0
    step: int = 0
    caps: Tuple[Capability, ...] = ()
    data: Tuple[Datum, ...] = ()
    requests: Tuple[RequestRecord, ...] = ()
    approvals: Tuple[ApprovalRecord, ...] = ()
    commits: Tuple[EffectRecord, ...] = ()
    tool_calls: Tuple[EffectRecord, ...] = ()
    history: Tuple[str, ...] = ()
    executed: Tuple[str, ...] = ()

    def with_history(self, event: str, action_name: str = "", **changes) -> "State":
        ex = self.executed + ((action_name,) if action_name else ())
        return replace(
            self,
            history=self.history + (event,),
            executed=ex,
            step=self.step + 1,
            **changes,
        )

    def request_owner(self, obj: str) -> Optional[str]:
        vals = [r.actor for r in self.requests if r.obj == obj]
        return vals[-1] if vals else None

    def latest_approval_before(self, obj: str, step: int) -> Optional[ApprovalRecord]:
        vals = [a for a in self.approvals if a.obj == obj and a.step < step]
        return max(vals, key=lambda a: a.step) if vals else None

    def latest_datum_before(self, key: str, step: int) -> Optional[Datum]:
        vals = [d for d in self.data if d.key == key and d.created_step < step]
        return max(vals, key=lambda d: d.created_step) if vals else None


@dataclass(frozen=True)
class Violation:
    kind: str
    message: str
    trace: Tuple[str, ...]
    state: State
