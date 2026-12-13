from __future__ import annotations

"""Dependency-light bounded SMT-LIB backend using the system libz3 via ctypes.

This module mirrors ``z3_backend.py`` but does not require the Python
``z3-solver`` package.  It exists so the artifact can execute solver-backed
differential validation in environments that expose libz3 but not its Python
bindings.  Satisfying schedules are always replayed through the source
operational semantics before being accepted as counterexamples.
"""

import ctypes
import ctypes.util
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from .actions import Action, apply
from .model import State, Violation
from .properties import check_state
from .wellformed import validate_actions


@dataclass(frozen=True)
class SMTLibResult:
    safe_within_bound: bool
    violation: Optional[Violation]
    schedule: tuple[str, ...] = ()
    raw_solver_output: str = ""


def _and(*xs: str) -> str:
    xs = tuple(x for x in xs if x)
    if not xs:
        return "true"
    if len(xs) == 1:
        return xs[0]
    return "(and " + " ".join(xs) + ")"


def _or(*xs: str) -> str:
    xs = tuple(x for x in xs if x)
    if not xs:
        return "false"
    if len(xs) == 1:
        return xs[0]
    return "(or " + " ".join(xs) + ")"


def _not(x: str) -> str:
    return f"(not {x})"


def _imp(a: str, b: str) -> str:
    return f"(=> {a} {b})"


def _b(v: bool) -> str:
    return "true" if v else "false"


def _cap_creators(actions: Sequence[Action]):
    return {a.cap_id: a for a in actions if a.kind in {"issue_cap", "delegate"} and a.cap_id}


def _static_cap(actions: Sequence[Action], cap_id: str, memo=None):
    memo = {} if memo is None else memo
    if cap_id in memo:
        return memo[cap_id]
    creators = _cap_creators(actions)
    a = creators.get(cap_id)
    if a is None:
        return None
    if a.kind == "issue_cap":
        result = {
            "creator": a, "owner": a.actor, "holder": a.actor,
            "tool": a.tool, "scope": a.scope,
            "depth_spec": ("const", 3 if a.depth_left is None else a.depth_left),
            "parent": None,
        }
    else:
        p = _static_cap(actions, a.parent_cap, memo)
        if p is None:
            return None
        result = {
            "creator": a, "owner": p["owner"], "holder": (a.delegatee or a.obj),
            "tool": p["tool"], "scope": a.scope,
            "depth_spec": (("const", a.depth_left) if a.depth_left is not None
                           else ("parent_minus_one", a.parent_cap)),
            "parent": a.parent_cap,
        }
    memo[cap_id] = result
    return result


def build_smt2(actions: Sequence[Action], bound: int, approval_ttl: int = 30,
               *, with_values: bool = True) -> tuple[str, list[str], list[str]]:
    if bound < 0:
        raise ValueError("bound must be non-negative")
    actions = tuple(actions)
    validate_actions(actions)
    n = len(actions)
    idx = {a.name: i for i, a in enumerate(actions)}
    by_name = {a.name: a for a in actions}
    p = {a.name: f"p{idx[a.name]}" for a in actions}
    t = {a.name: f"t{idx[a.name]}" for a in actions}
    ex = {a.name: f"(>= {p[a.name]} 0)" for a in actions}
    lines = ["(set-logic QF_LIA)", "(set-option :produce-models true)"]
    for a in actions:
        lines += [f"(declare-const {p[a.name]} Int)", f"(declare-const {t[a.name]} Int)"]
        lines += [f"(assert (>= {p[a.name]} -1))", f"(assert (< {p[a.name]} {bound}))",
                  f"(assert (>= {t[a.name]} 0))"]

    # Unique executed positions.
    for i, a in enumerate(actions):
        for b in actions[i+1:]:
            lines.append("(assert " + _imp(_and(ex[a.name], ex[b.name]),
                                             f"(distinct {p[a.name]} {p[b.name]})") + ")")

    # Occupied positions form a prefix.
    for k in range(1, bound):
        has_k = _or(*(f"(and {ex[a.name]} (= {p[a.name]} {k}))" for a in actions))
        has_prev = _or(*(f"(and {ex[a.name]} (= {p[a.name]} {k-1}))" for a in actions))
        lines.append("(assert " + _imp(has_k, has_prev) + ")")

    # Exact cumulative duration at completion of each action.
    for a in actions:
        terms = [f"(ite (and {ex[b.name]} (<= {p[b.name]} {p[a.name]})) {max(0,b.delay)} 0)"
                 for b in actions]
        total = "0" if not terms else (terms[0] if len(terms)==1 else "(+ " + " ".join(terms) + ")")
        lines.append("(assert " + _imp(ex[a.name], f"(= {t[a.name]} {total})") + ")")

    # Direct requirements.
    for a in actions:
        for r in a.requires:
            if r not in by_name:
                lines.append(f"(assert (not {ex[a.name]}))")
            else:
                lines.append("(assert " + _imp(ex[a.name], _and(ex[r], f"(< {p[r]} {p[a.name]})")) + ")")

    requests = [a for a in actions if a.kind == "request"]
    approvals = [a for a in actions if a.kind == "approve"]
    commits = [a for a in actions if a.kind == "commit"]
    observes = [a for a in actions if a.kind == "observe"]
    verifies = [a for a in actions if a.kind == "verify_data"]
    tool_calls = [a for a in actions if a.kind == "tool_call"]

    # Source operational guards.
    for group in (requests, commits):
        for i, a in enumerate(group):
            for b in group[i+1:]:
                if a.obj == b.obj:
                    lines.append("(assert " + _not(_and(ex[a.name], ex[b.name])) + ")")
    for a in approvals:
        prior = [_and(ex[r.name], f"(< {p[r.name]} {p[a.name]})") for r in requests if r.obj == a.obj]
        lines.append("(assert " + _imp(ex[a.name], _or(*prior)) + ")")
    for v in verifies:
        prior = [_and(ex[o.name], f"(< {p[o.name]} {p[v.name]})") for o in observes if o.key == v.key]
        lines.append("(assert " + _imp(ex[v.name], _or(*prior)) + ")")

    creators = _cap_creators(actions)
    cap_info = {cid: _static_cap(actions, cid) for cid in creators}

    def issued(cid: str) -> str:
        return t[cap_info[cid]["creator"].name]
    def expires(cid: str) -> str:
        a = cap_info[cid]["creator"]
        return f"(+ {t[a.name]} {a.ttl})"
    def depth(cid: str) -> str:
        tag, val = cap_info[cid]["depth_spec"]
        if tag == "const":
            return str(val)
        return f"(- {depth(val)} 1)"

    for a in [x for x in actions if x.kind == "delegate"]:
        info = cap_info.get(a.parent_cap)
        if info is None:
            lines.append(f"(assert (not {ex[a.name]}))")
            continue
        pc = info["creator"]
        structural = _and(
            ex[pc.name], f"(< {p[pc.name]} {p[a.name]})", _b(info["holder"] == a.actor),
            f"(<= {issued(a.parent_cap)} {t[a.name]})",
            f"(<= {t[a.name]} {expires(a.parent_cap)})",
        )
        lines.append("(assert " + _imp(ex[a.name], structural) + ")")

    bad: list[str] = []

    # Separation of duty.
    for ap in approvals:
        for rq in requests:
            if rq.obj == ap.obj and rq.actor == ap.actor:
                bad.append(_and(ex[ap.name], ex[rq.name], f"(< {p[rq.name]} {p[ap.name]})"))

    # Approval existence/freshness.
    for c in commits:
        aps = [a for a in approvals if a.obj == c.obj]
        prior = [_and(ex[a.name], f"(< {p[a.name]} {p[c.name]})") for a in aps]
        if not prior:
            bad.append(ex[c.name])
        else:
            bad.append(_and(ex[c.name], _not(_or(*prior))))
            latest_cases = []
            for a in aps:
                later = [_and(ex[b.name], f"(< {p[a.name]} {p[b.name]})", f"(< {p[b.name]} {p[c.name]})")
                         for b in aps if b.name != a.name]
                is_latest = _and(ex[a.name], f"(< {p[a.name]} {p[c.name]})", _not(_or(*later)))
                latest_cases.append(_and(is_latest, f"(> (- {t[c.name]} {t[a.name]}) {approval_ttl})"))
            bad.append(_and(ex[c.name], _or(*latest_cases)))

    # Verification authority: executing an untrusted verify_data action is bad.
    for v in verifies:
        if not v.trusted_verifier:
            bad.append(ex[v.name])

    # Capability attenuation.
    for cid, info in cap_info.items():
        a = info["creator"]
        bad.append(_and(ex[a.name], f"(< {depth(cid)} 0)"))
        bad.append(_and(ex[a.name], f"(< {expires(cid)} {issued(cid)})"))
        if info["parent"]:
            pid = info["parent"]
            pi = cap_info.get(pid)
            if pi is None:
                continue
            bad.append(_and(ex[a.name], _b(not info["scope"].issubset(pi["scope"]))))
            bad.append(_and(ex[a.name], f"(> {expires(cid)} {expires(pid)})"))
            bad.append(_and(ex[a.name], f"(>= {depth(cid)} {depth(pid)})"))

    # Tool authorization.
    for call in tool_calls:
        info = cap_info.get(call.cap_id)
        if info is None:
            bad.append(ex[call.name])
        else:
            ca = info["creator"]
            priorcap = _and(ex[ca.name], f"(< {p[ca.name]} {p[call.name]})")
            bad.append(_and(ex[call.name], _not(priorcap)))
            if info["holder"] != call.actor:
                bad.append(ex[call.name])
            if info["tool"] != call.tool:
                bad.append(ex[call.name])
            if call.operation not in info["scope"]:
                bad.append(ex[call.name])
            bad.append(_and(ex[call.name], _or(
                f"(< {t[call.name]} {issued(call.cap_id)})",
                f"(> {t[call.name]} {expires(call.cap_id)})",
            )))

    # Explicit definitions preserve sharing in emitted SMT-LIB syntax.
    effects = [a for a in actions if a.kind in {"commit", "tool_call"} and a.critical]
    for ei, eff in enumerate(effects):
        for key in dict.fromkeys(eff.uses_data):
            obs = [o for o in observes if o.key == key]
            vs = [(vi, v) for vi, v in enumerate(verifies) if v.key == key]
            latest_v = {}
            for vi, v in vs:
                later = [_and(ex[w.name], f"(< {p[v.name]} {p[w.name]})",
                              f"(< {p[w.name]} {p[eff.name]})") for _, w in vs if w != v]
                term = _and(ex[v.name], f"(< {p[v.name]} {p[eff.name]})", _not(_or(*later)))
                sym = f"lv_{ei}_{vi}"
                lines.append(f"(define-fun {sym} () Bool {term})")
                latest_v[v.name] = sym
            acceptable_latest = []
            for o in obs:
                newer = [_and(ex[q.name], f"(< {p[o.name]} {p[q.name]})",
                              f"(< {p[q.name]} {p[eff.name]})") for q in obs if q != o]
                latest = _and(ex[o.name], f"(< {p[o.name]} {p[eff.name]})", _not(_or(*newer)))
                verified = [_and(latest_v[v.name], f"(< {p[o.name]} {p[v.name]})",
                                 _b(v.trusted_verifier)) for _, v in vs]
                acceptable_latest.append(_and(latest, _or(_b(o.trusted), _or(*verified))))
            bad.append(_and(ex[eff.name], _not(_or(*acceptable_latest))))

    lines.append("(assert " + _or(*bad) + ")")
    lines.append("(check-sat)")
    if with_values and actions:
        lines.append("(get-value (" + " ".join(p[a.name] for a in actions) + "))")
    return "\n".join(lines) + "\n", [p[a.name] for a in actions], [t[a.name] for a in actions]


def _find_z3_library(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("Z3_LIBRARY")
    if env:
        return env
    found = ctypes.util.find_library("z3")
    if found:
        return found
    # z3-solver wheels bundle the shared library under the Python package.
    try:
        import z3  # type: ignore
        pkg = Path(z3.__file__).resolve().parent
        for name in ("libz3.so", "libz3.so.4", "libz3.dylib", "libz3.dll"):
            candidate = pkg / "lib" / name
            if candidate.exists():
                return str(candidate)
    except Exception:
        pass
    for candidate in (
        "/lib/x86_64-linux-gnu/libz3.so.4",
        "/usr/lib/x86_64-linux-gnu/libz3.so.4",
        "/opt/homebrew/lib/libz3.dylib",
        "/usr/local/lib/libz3.dylib",
    ):
        if Path(candidate).exists():
            return candidate
    raise RuntimeError("libZ3 not found; install Z3 or set Z3_LIBRARY")


class _LibZ3:
    def __init__(self, path: str | None = None):
        self.path = _find_z3_library(path)
        self.lib = ctypes.CDLL(self.path)
        self.lib.Z3_mk_config.restype = ctypes.c_void_p
        self.lib.Z3_mk_context_rc.argtypes = [ctypes.c_void_p]
        self.lib.Z3_mk_context_rc.restype = ctypes.c_void_p
        self.lib.Z3_del_config.argtypes = [ctypes.c_void_p]
        self.lib.Z3_del_context.argtypes = [ctypes.c_void_p]
        self.lib.Z3_eval_smtlib2_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self.lib.Z3_eval_smtlib2_string.restype = ctypes.c_char_p
        self.lib.Z3_get_version.argtypes = [
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
        ]

    def version(self) -> str:
        major=ctypes.c_uint(); minor=ctypes.c_uint(); build=ctypes.c_uint(); rev=ctypes.c_uint()
        self.lib.Z3_get_version(ctypes.byref(major),ctypes.byref(minor),ctypes.byref(build),ctypes.byref(rev))
        return f"{major.value}.{minor.value}.{build.value}.{rev.value}"

    def eval(self, text: str) -> str:
        cfg = self.lib.Z3_mk_config()
        ctx = self.lib.Z3_mk_context_rc(cfg)
        self.lib.Z3_del_config(cfg)
        try:
            out = self.lib.Z3_eval_smtlib2_string(ctx, text.encode("utf-8"))
            return out.decode("utf-8", errors="replace")
        finally:
            self.lib.Z3_del_context(ctx)


def verify_smtlib(actions: Sequence[Action], bound: int, approval_ttl: int = 30,
                  *, library: str | None = None) -> SMTLibResult:
    # Query status first. Asking get-value after UNSAT makes the low-level Z3
    # evaluator report a model-unavailable error, so model extraction is a
    # second solver call only for SAT instances.
    status_smt2, _, _ = build_smt2(actions, bound, approval_ttl, with_values=False)
    z = _LibZ3(library)
    status_raw = z.eval(status_smt2)
    first = status_raw.strip().splitlines()[0].strip() if status_raw.strip() else ""
    if first == "unsat":
        return SMTLibResult(True, None, (), status_raw)
    if first != "sat":
        raise RuntimeError(f"libZ3 returned unexpected output: {status_raw}")

    smt2, _, _ = build_smt2(actions, bound, approval_ttl, with_values=True)
    raw = z.eval(smt2)
    vals = {m.group(1): int(m.group(2)) for m in re.finditer(r"\((p\d+)\s+(-?\d+)\)", raw)}
    scheduled = []
    for i, a in enumerate(actions):
        pos = vals.get(f"p{i}", -1)
        if pos >= 0:
            scheduled.append((pos, a.name))
    scheduled.sort()
    order = tuple(name for _, name in scheduled)

    by_name = {a.name: a for a in actions}
    state = State()
    violation = None
    for name in order:
        ns = apply(state, by_name[name])
        if ns is None:
            raise AssertionError(f"SMT-LIB schedule is not executable at {name}: {order}")
        state = ns
        violation = check_state(state, approval_ttl=approval_ttl)
        if violation:
            break
    if violation is None:
        raise AssertionError(f"SMT-LIB model did not replay to a violation: {order}\n{raw}")
    return SMTLibResult(False, violation, order, raw)


def export_smt2(actions: Sequence[Action], bound: int, path: str | Path,
                approval_ttl: int = 30) -> Path:
    text, _, _ = build_smt2(actions, bound, approval_ttl, with_values=True)
    p = Path(path)
    p.write_text(text, encoding="utf-8")
    return p
